"""Context uses only isolated tablet data and app-only settings."""
import os
import sqlite3
import sys
import tempfile
from contextlib import closing
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

tmp = tempfile.TemporaryDirectory()
home = Path(tmp.name)
data = home / "rivia"
os.environ.update(
    HOME=str(home),
    RIVIA_HOME=str(home),
    RIVIA_DIR=str(data),
    RIVIA_DOTDIR=str(home / ".rivia"),
    RIVIA_DB=str(home / "auth.db"),
    RIVIA_ADMIN_TOKEN_PATH=str(home / "admin.token"),
)
os.environ.pop("RIVIA_CONNECTORS_DIR", None)
os.environ.pop("RIVIA_APPS_DIR", None)

import _paths

_paths.add_code_to_path()

import rivia_context as context
import rivia_routines as routines
import rivia_speak as speak
import rivia_store as store
import rivia_toggles as toggles
import rivia_triggers as triggers


def rejects(error, call, *args, **kwargs):
    try:
        call(*args, **kwargs)
    except error:
        return
    raise AssertionError(f"{call.__name__} accepted {kwargs}")


def events():
    with closing(sqlite3.connect(db_path)) as db:
        return db.execute("select at, signal, value from events order by rowid").fetchall()


def send(at, **flags):
    return routines.set_presence(False, False, now=at, door="app_button", **flags)


db_path = data / "context" / "context.db"
friday = datetime(2026, 12, 18, 19, 40)
ts = routines._now(friday)
switches = {"ctx": False, "ctx.presence": True}

assert Path(store.db_path("context/context")) == db_path
assert context._runs("ctx.test_unknown_switch") is False
with patch.object(toggles, "runs", side_effect=lambda switch: switches.get(switch, False)):
    send(ts, headphones=True)
    assert not data.exists()
    assert context.situation_line(ts) == ""

    switches.update({"ctx": True, "ctx.presence": False})
    send(ts, headphones=True)
    assert not data.exists()
    assert context.current(ts)["presence"] is None
    assert "headphones" not in context.situation_line(ts)

    switches["ctx.presence"] = True
    assert context.current(ts)["presence"] is None
    for door in ("admin", "rivia", ""):
        rejects(PermissionError, context.get_settings, door=door)
        rejects(PermissionError, context.update_settings, {"trigger_level": 3}, door=door)
    assert not data.exists()
    db_path.parent.mkdir(parents=True)
    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute("create table events(at real not null, signal text not null, value integer not null)")
        db.execute("insert into events(rowid, at, signal, value) values (7, ?, 'dnd', 0)", (ts - 100,))
    assert context.get_settings(door="app_button") == {"keep_days": 30, "trigger_level": 1}
    assert context.get_settings(door="app_button") == {"keep_days": 30, "trigger_level": 1}
    with closing(sqlite3.connect(db_path)) as db, db:
        assert db.execute("select rowid, at, signal, value, typeof(value) from events").fetchall() == [
            (7, ts - 100, "dnd", "0", "text"),
        ]
        db.execute("delete from events")
    for key, maximum in (("keep_days", 90), ("trigger_level", 3)):
        for bad in (0, maximum + 1, True, 1.0, "1"):
            rejects(ValueError, context.update_settings, {key: bad}, door="app_button")
    rejects(ValueError, context.update_settings, {"quiet_start": "22:00"}, door="app_button")
    assert context.update_settings({"keep_days": 90, "trigger_level": 3}, door="app_button") == {
        "keep_days": 90, "trigger_level": 3,
    }
    assert context.update_settings({"keep_days": 1}, door="app_button") == {
        "keep_days": 1, "trigger_level": 3,
    }

    on_event = Mock(side_effect=RuntimeError)
    trigger_module = {"rivia_triggers": SimpleNamespace(on_event=on_event)}
    with patch.dict(sys.modules, trigger_module):
        send(ts, headphones=True, dnd=True)
        on_event.assert_not_called()
    first = events()
    assert set(first) == {(ts, "headphones", "1"), (ts, "dnd", "1"),
                          (ts, "live", "0"), (ts, "audio_on", "0")}
    assert context.current(ts)["since"] == dict.fromkeys(
        ("headphones", "dnd", "live", "audio_on"), ts)
    send(ts + 30, headphones=True, dnd=True)
    assert events() == first
    picture = context.current(ts + 30)
    assert picture["presence"]["headphones"] is True
    assert picture["since"]["headphones"] == ts
    assert context.current(ts + 149)["presence"] is not None
    assert context.current(ts + 150)["presence"] is None

    loc_off_clause = (
        "location sensing is off, so you can't tell where he is (he can turn it on in the Rivia app: Settings, Sensing)"
    )
    line = context.situation_line(ts + 30)
    # Live call, Dec 24, 11:35 PM: "What's the weather outside?" -> "I can't check the live weather for you", with location off and on alike.
    assert line.endswith(context.TOWN_HINT) and "ask him, then look it up" in context.TOWN_HINT
    for phrase in ("Friday evening", "7:40 PM", loc_off_clause, "Do Not Disturb",
                   "since 7:40 PM", "11:30 PM"):
        assert phrase in line, line
    assert "headphones" not in line, line
    bare = line.removesuffix(context.TOWN_HINT)
    assert len(bare) <= 240 and bare.count(".") == 1
    assert "fear" not in line.lower() and "scared" not in line.lower()

    switches["ctx.location"] = True
    line_loc_on = context.situation_line(ts + 30)
    assert line_loc_on.endswith(context.TOWN_HINT)
    for phrase in ("Friday evening", "7:40 PM", "Do Not Disturb", "headphones",
                   "since 7:40 PM", "11:30 PM"):
        assert phrase in line_loc_on, line_loc_on
    bare_loc_on = line_loc_on.removesuffix(context.TOWN_HINT)
    assert loc_off_clause not in line_loc_on and len(bare_loc_on) <= 240 and bare_loc_on.count(".") == 1
    switches.pop("ctx.location")

    with patch.dict(sys.modules, trigger_module):
        assert send(ts + 40, headphones=False, dnd=True)["ok"]
    event, event_now = on_event.call_args.args   # on_event(event, now): rivia_triggers builds its own snapshot
    assert on_event.call_count == 1
    assert context.current(ts + 40)["presence"]["headphones"] is False
    assert event == {"at": ts + 40, "signal": "headphones", "value": False}
    assert event_now == ts + 40
    assert events() == first + [(ts + 40, "headphones", "0")]
    assert context.current(ts + 40)["since"]["headphones"] == ts + 40
    assert "headphones" not in context.situation_line(ts + 40)

    on_event.reset_mock()
    stable_at = ts + 25 * 3600
    lock_states = []
    connect = store.connect

    def observe_connect(*args):
        lock_states.append(context._LOCK.locked())
        return connect(*args)

    with patch.dict(sys.modules, trigger_module), patch.object(store, "connect", observe_connect):
        send(stable_at, headphones=False, dnd=True)
        send(stable_at + 1, headphones=False, dnd=True)
        on_event.assert_not_called()
    assert lock_states == [False, False]
    assert set(events()) == {
        (stable_at, signal, value)
        for signal, value in (("headphones", "0"), ("dnd", "1"), ("live", "0"), ("audio_on", "0"))
    }
    assert context.current(stable_at + 1)["since"]["dnd"] == stable_at
    assert context.current(stable_at + 1)["since"]["headphones"] == stable_at

    saved = events()
    send(stable_at - 1, dnd=False)
    assert events() == saved
    assert context.current(stable_at + 1)["presence"]["dnd"] is True

    for hour, part in ((0, "late night"), (5, "early morning"), (8, "morning"),
                       (12, "afternoon"), (17, "evening"), (21, "night")):
        local = datetime(2026, 12, 19, hour)
        picture = context.current(local)
        assert picture["part_of_day"] == part
        assert picture["weekend"] and picture["weekday"] == "Saturday"
        assert picture["quiet_now"] == (hour < 9)
    assert not context.current(friday)["weekend"]

    dense_at = stable_at + 2
    routines.set_presence(True, True, now=dense_at,
                          **dict.fromkeys(routines.PRESENCE_FLAGS, True))
    line = context.situation_line(dense_at)
    assert loc_off_clause in line and "Do Not Disturb" in line and "headphones" not in line and len(line.removesuffix(context.TOWN_HINT)) <= 240
    assert "fear" not in line.lower() and "scared" not in line.lower()
    switches["ctx.location"] = True
    line_loc_on = context.situation_line(dense_at)
    assert loc_off_clause not in line_loc_on and "Do Not Disturb" in line_loc_on and "headphones" in line_loc_on
    assert len(line_loc_on.removesuffix(context.TOWN_HINT)) <= 240
    assert "fear" not in line_loc_on.lower() and "scared" not in line_loc_on.lower()
    switches.pop("ctx.location")
    assert context.situation_line(datetime(2026, 12, 20, 1)).endswith("quiet hours are active." + context.TOWN_HINT)
    with patch.object(context, "current", side_effect=RuntimeError):
        assert context.situation_line(dense_at) == ""
    with patch.object(store, "connect", side_effect=sqlite3.OperationalError):
        assert send(dense_at + 1, headphones=False)["ok"]

    context.update_settings({"keep_days": 90}, door="app_button")
    changed_at = dense_at + 2
    send(changed_at, headphones=False)
    assert (dense_at, "headphones", "1") in events()
    with patch.object(routines, "NOW", return_value=changed_at + 86401):
        context.update_settings({"keep_days": 1}, door="app_button")
    assert (dense_at, "headphones", "1") not in events()
    assert not any(signal == "headphones" for _, signal, _ in events())

    for switch in switches:
        changed_at += 2 * 86400
        send(changed_at, headphones=True)
        send(changed_at + 1, headphones=False)
        assert (changed_at, "headphones", "1") in events()
        switches[switch] = False
        dropped_at = changed_at + 86402
        saved = events()
        with patch.dict(sys.modules, trigger_module):
            on_event.reset_mock()
            send(dropped_at, headphones=True)
            on_event.assert_not_called()
        assert saved and events() == []
        assert context.current(dropped_at)["presence"] is None
        switches[switch] = True

    switches["ctx"] = False
    assert context.situation_line(dense_at) == ""

with patch.object(toggles, "runs", side_effect=toggles.ToggleError("unknown", "unknown switch")):
    saved = events()
    send(dropped_at + 1, headphones=False)
    assert events() == saved
    assert context.situation_line(dropped_at + 1) == ""

assert set(home.iterdir()) == {data}
assert set(data.iterdir()) == {db_path.parent}
assert set(db_path.parent.iterdir()) == {db_path}

morning = routines._now(datetime(2027, 1, 4, 9, 0))
with patch.object(toggles, "runs", side_effect={"ctx": True, "ctx.presence": True, "triggers": True}.get):
    triggers.add("Headphones", "change", {"signal": "headphones", "to": True, "for_min": 5},
                 "Offer a podcast", now=morning)
    triggers.add("DND", "change", {"signal": "dnd", "to": True}, "Quiet time", now=morning)
    with patch.object(speak, "enqueue") as enqueue:
        send(morning, headphones=False)
        send(morning + 60, headphones=True)
        assert context.current(morning + 19 * 60)["presence"] is None
        before_gap = events()
        send(morning + 20 * 60, headphones=True, dnd=True)
        assert events() == before_gap + [(morning + 20 * 60, "dnd", "1")]
        assert context.current(morning + 20 * 60)["since"]["headphones"] == morning + 20 * 60
        assert triggers.tick(morning + 20 * 60) == []
        for minute in (21, 22, 23, 24):
            send(morning + minute * 60, headphones=True, dnd=True)
            assert triggers.tick(morning + minute * 60) == []
        enqueue.assert_not_called()
        assert [firing["name"] for firing in triggers.tick(morning + 25 * 60)] == ["Headphones"]
        enqueue.assert_called_once()

# T182: app_open handling and follow-up hook through real record_presence (first sighting, restart, repeated open)
t_fu = routines._now(datetime(2027, 2, 1, 9, 5))
fu_calls = []
trig_calls = []
fu_mod = SimpleNamespace(on_event=lambda ev, now: fu_calls.append((ev, now)))
trig_mod = SimpleNamespace(on_event=lambda ev, now: trig_calls.append((ev, now)))
with patch.object(toggles, "runs", side_effect={"ctx": True, "ctx.presence": True, "triggers": True}.get), \
        patch.dict(sys.modules, {"rivia_followups": fu_mod, "rivia_triggers": trig_mod}):
    # 1. First sighting of app_open=True (no earlier app_open row): seeds context, skips triggers, notifies followups
    send(t_fu, app_open=True)
    assert trig_calls == [], f"first app_open sighting must not fire triggers: {trig_calls}"
    assert fu_calls == [({"at": t_fu, "signal": "app_open", "value": True}, t_fu)], fu_calls

    # 2. Repeated app_open=True (e.g. app stayed open as quiet hours ended): still notifies followups, not triggers
    fu_calls.clear()
    send(t_fu + 60, app_open=True)
    assert trig_calls == []
    assert fu_calls == [({"at": t_fu + 60, "signal": "app_open", "value": True}, t_fu + 60)], fu_calls

    # 3. After simulated restart where last stored DB row was app_open='1': still notifies followups, not triggers
    fu_calls.clear()
    context._accepted = None
    send(t_fu + 120, app_open=True)
    assert trig_calls == []
    assert fu_calls == [({"at": t_fu + 120, "signal": "app_open", "value": True}, t_fu + 120)], fu_calls

    # 4. Out-of-order stale app_open=True is ignored
    fu_calls.clear()
    send(t_fu + 110, app_open=True)
    assert fu_calls == []

    # 5. app_open=False does not notify followups
    fu_calls.clear()
    send(t_fu + 130, app_open=False, headphones=False)
    assert fu_calls == []

    # 6. Transition app_open False->True in a batch with another trigger runs ALL triggers before followups, once
    order = []
    fu_mod.on_event = lambda ev, now: order.append(("followup", ev["signal"]))
    trig_mod.on_event = lambda ev, now: order.append(("trigger", ev["signal"]))
    send(t_fu + 140, app_open=True, headphones=True)
    assert order[-1] == ("followup", "app_open"), order
    assert order.count(("followup", "app_open")) == 1, order
    assert ("trigger", "headphones") in order and ("trigger", "app_open") in order, order

print("context: change-only history, retention, settings, and situation line")
