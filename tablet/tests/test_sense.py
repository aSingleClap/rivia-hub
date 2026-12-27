"""App-only readings, private storage and label-only inferences."""
import json
import os
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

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
    RIVIA_JWT_KEY="sense-test-only-signing-material",
)
os.environ.pop("RIVIA_CONNECTORS_DIR", None)
os.environ.pop("RIVIA_APPS_DIR", None)

import _paths

_paths.add_code_to_path()

from starlette.testclient import TestClient

import rivia_auth as auth
import rivia_context as context
import rivia_routines as routines
import rivia_sense_app as phone
import rivia_toggles as toggles
import rivia_triggers as triggers

now = 1800000000
switches = dict.fromkeys(("ctx", "ctx.location", "ctx.motion", "ctx.wifi"), False)
store_path = data / "context" / "context.db"
raw_ssid = "private-ssid-987"
lat = 41.123456
lon = -74.654321
speed = 12.34567


def location(at, offset=0, accuracy=5):
    return {"kind": "location", "at": at, "lat": lat + offset, "lon": lon,
            "accuracy_m": accuracy, "speed_mps": speed}


def activity(at, kind="in_vehicle", transition="enter"):
    return {"kind": "activity", "at": at, "type": kind, "transition": transition}


def wifi(at, ssid=raw_ssid):
    return {"kind": "wifi", "at": at, "ssid": ssid}


def fence(at, place_id, transition):
    return {"kind": "geofence", "at": at, "place_id": place_id, "transition": transition}


def send(at, *readings):
    return context.record_sense({"readings": list(readings)}, door=phone.DOOR, now=at)


def rows(query):
    with closing(sqlite3.connect(store_path)) as db:
        return db.execute(query).fetchall()


with (
    TestClient(auth.build_app(extra_routes=phone.routes())) as client,
    patch.object(toggles, "runs", side_effect=switches.get),
    patch.object(routines, "NOW", return_value=now),
    patch.object(triggers, "on_event") as on_event,
):
    headers = {"Authorization": "Bearer " + auth.mint_door_token("app", 1)["token"]}
    admin = {"Authorization": "Bearer " + auth.mint_door_token("admin", 1)["token"]}
    for route in phone.routes():
        method = client.get if route.path == phone.SCREEN_PATH else client.post
        assert method(route.path).status_code == 401
        assert method(route.path, headers=admin).status_code == 403
    for path in ("/rivia/v1/turn/sense", "/hub/v1/turn/sense"):
        assert client.post(path, headers=headers if path.startswith("/rivia") else admin).status_code == 404
    assert client.get(phone.SENSE_PATH, headers=headers).status_code == 405
    assert client.post(phone.SCREEN_PATH, headers=headers).status_code == 405
    for body in (
        [], {}, {"readings": [wifi(now)] * 51}, {"readings": [None]},
        {"readings": [wifi(now), location(now, accuracy=5001)]},
        {"readings": [{**location(now), "lat": 91}]},
        {"readings": [{**location(now), "lon": -181}]},
        {"readings": [wifi(now - 86401)]}, {"readings": [wifi(now + 301)]},
        {"readings": [wifi(now, "x" * 65)]}, {"readings": [activity(now, "driving")]},
        {"readings": [fence(now, True, "enter")]}, {"readings": [fence(now, 1, "outside")]},
    ):
        response = client.post(phone.SENSE_PATH, headers=headers, json=body)
        assert response.status_code == 400 and response.json()["code"] == "bad_request"
    payload = json.dumps({"readings": []})
    at_limit = payload.ljust(phone.MAX_SENSE_BYTES)
    assert client.post(phone.SENSE_PATH, headers=headers, content=at_limit).status_code == 200
    for body in ("{", at_limit + " ", '{"readings":[{"kind":"location","at":NaN}]}'):
        response = client.post(phone.SENSE_PATH, headers=headers, content=body)
        assert response.status_code == 400 and response.json()["code"] == "bad_request"
    batch = (location(now), activity(now), wifi(now), fence(now, 1, "enter"))
    assert send(now, *batch) == {"ok": True, "stored": 0, "dropped": 4}
    switches["ctx"] = True
    assert send(now, *batch) == {"ok": True, "stored": 0, "dropped": 4}
    assert not store_path.exists()
    on_event.assert_not_called()
    switches.update(dict.fromkeys(switches, True))
    switches["ctx"] = False
    assert send(now, *batch)["dropped"] == 4
    assert context.situation_line(now) == ""
    switches["ctx"] = True

    def post(path, body):
        response = client.post(path, headers=headers, json=body)
        assert response.status_code == 200, response.text
        return response.json()

    def core(e):
        return {k: v for k, v in e.items() if k != "at"}

    home_fields = {"name": "Home", "lat": lat, "lon": lon, "radius_m": 100}
    screen = post(phone.PLACES_PATH, {"action": "add", **home_fields})
    home_id = screen["places"][0]["id"]
    assert post(phone.SENSE_PATH, {"readings": [location(now), activity(now), wifi(now)]}) == {
        "ok": True, "stored": 3, "dropped": 0,
    }
    events = [call.args[0] for call in on_event.call_args_list]
    # Every event carries its time and the value before it (contract change, Dec 19).
    assert all(e.get("at") == now and "previous" in e for e in events), events
    assert [core(e) for e in events] == [
        {"signal": "motion", "value": "in_vehicle", "previous": None},
        {"signal": "place", "value": home_id, "transition": "arrive", "previous": None},
        {"signal": "wifi", "value": "", "previous": None},
    ]
    picture = context.current(now)
    assert picture["place"] == {"id": home_id, "name": "Home", "since": now}
    with patch.object(context, "_last_event", return_value=None):   # at home, but no "arrived" yet: not a minute away from it
        assert context.current(now)["distance"] is None and "from home" not in context.situation_line(now)
    assert picture["motion"] == {"type": "in_vehicle", "since": now}
    assert picture["wifi"] == {"name": "an unknown network", "known": False, "since": now}
    assert picture["distance"] is None
    loc_off_clause = (
        "location sensing is off, so you can't tell where he is (he can turn it on: Settings, What she can use, Sensing)"
    )
    line = context.situation_line(now)
    for label in ("he's at Home", "driving", "on an unknown Wi-Fi"):
        assert label in line
    assert loc_off_clause not in line
    for raw in (str(lat), str(lon), str(speed), raw_ssid):
        assert raw not in line and raw not in json.dumps(picture)
    assert len(line) <= 240
    screen = client.get(phone.SCREEN_PATH, headers=headers).json()
    assert screen["last_reading"] == {"location": now, "activity": now, "wifi": now, "geofence": None}
    assert set(screen) == {"ok", "places", "wifi_names", "switches", "current", "last_reading"}
    assert str(speed) not in json.dumps(screen)
    assert raw_ssid not in json.dumps(screen)

    on_event.reset_mock()
    post(phone.WIFI_PATH, {"action": "name", "ssid": raw_ssid, "name": "Home"})
    assert "on Home Wi-Fi" in context.situation_line(now)
    post(phone.WIFI_PATH, {"action": "forget", "ssid": raw_ssid})
    assert "on an unknown Wi-Fi" in context.situation_line(now)
    post(phone.WIFI_PATH, {"action": "name", "ssid": raw_ssid, "name": "Home"})
    send(now + 10, location(now + 10, .0012), wifi(now + 10), activity(now + 10))
    on_event.assert_not_called()
    assert context.current(now + 10)["place"]["since"] == now
    assert context.current(now + 10)["motion"]["since"] == now

    send(now + 20, location(now + 20, .005))
    assert core(on_event.call_args.args[0]) == {"signal": "place", "value": None, "transition": "leave",
                                               "previous": home_id}
    assert context.current(now + 20)["distance"] == {"place": "home", "minutes": 1, "by": "car"}
    send(now + 21, activity(now + 21, transition="exit"))
    assert core(on_event.call_args.args[0]) == {"signal": "motion", "value": "unknown", "previous": "in_vehicle"}
    assert context.current(now + 21)["distance"] == {"place": "home", "minutes": 7, "by": "foot"}
    assert "about 7 minutes' walk from home" in context.situation_line(now + 21)
    assert context.current(now + 1220)["distance"] is None
    assert context.current(now + 1821)["motion"] is None

    # Dec 25: at work, 5 miles from home and walking around, she told him "about 96 minutes from home".
    send(now + 22, location(now + 22, .073), activity(now + 22, "walking"))
    assert context.current(now + 22)["motion"]["type"] == "walking"
    assert context.current(now + 22)["distance"] == {"place": "home", "minutes": 14, "by": "car"}
    assert "about 14 minutes' drive from home" in context.situation_line(now + 22)

    on_event.reset_mock()
    send(now + 30, fence(now + 30, home_id, "enter"), location(now + 30, .0005))
    send(now + 31, fence(now + 31, home_id, "dwell"))
    assert on_event.call_count == 1
    assert core(on_event.call_args.args[0]) == {"signal": "place", "value": home_id, "transition": "arrive",
                                               "previous": None}
    assert context.current(now + 3630)["place"]["id"] == home_id
    assert context.current(now + 3631)["place"] is None
    assert context.current(now + 3631)["wifi"] is None
    # A lost exit: the last fence still says "enter", but a fresh location is far outside (Dec 19 review fix).
    send(now + 31.5, location(now + 31.5, .05))
    assert context.current(now + 31.5)["place"] is None
    send(now + 31.7, location(now + 31.7, .0005))
    assert context.current(now + 31.7)["place"]["id"] == home_id
    send(now + 32, fence(now + 32, home_id, "exit"), location(now + 32))
    assert context.current(now + 32)["place"] is None
    assert core(on_event.call_args.args[0]) == {"signal": "place", "value": None, "transition": "leave",
                                               "previous": home_id}
    send(now + 33, wifi(now + 33, None))
    assert {k: v for k, v in core(on_event.call_args.args[0]).items() if k != "previous"} == {"signal": "wifi",
                                                                                             "value": None}
    assert context.current(now + 33)["wifi"] is None

    with patch.object(routines, "NOW", return_value=now + 632):
        response = client.post(phone.PLACES_PATH, headers=headers,
                               json={"action": "add_here", "name": "Work", "radius_m": 50})
        assert response.status_code == 400
    with patch.object(routines, "NOW", return_value=now + 631):
        screen = post(phone.PLACES_PATH, {"action": "add_here", "name": "Work", "radius_m": 50})
        work = screen["places"][1]
        assert work["lat"] == lat and work["lon"] == lon
        screen = post(phone.PLACES_PATH, {"action": "update", "id": work["id"],
                                          **home_fields, "name": "Office"})
        assert screen["places"][1]["name"] == "Office"
        screen = post(phone.PLACES_PATH, {"action": "delete", "id": work["id"]})
        assert len(screen["places"]) == 1

    switches["ctx.location"] = False
    assert send(now + 640, location(now + 640), fence(now + 640, home_id, "enter"))["dropped"] == 2
    assert context.current(now + 640)["place"] is None
    assert context.current(now + 640)["distance"] is None
    off_line = context.situation_line(now + 640)
    assert loc_off_clause in off_line and len(off_line) <= 240
    for raw in (str(lat), str(lon)):
        assert raw not in off_line
    switches["ctx.motion"] = False
    assert send(now + 641, activity(now + 641))["dropped"] == 1
    assert context.current(now + 641)["motion"] is None
    switches["ctx.wifi"] = False
    assert send(now + 642, wifi(now + 642))["dropped"] == 1
    assert context.current(now + 642)["wifi"] is None

    context.update_settings({"keep_days": 1}, door=phone.DOOR)
    send(now + 86434)
    for table in ("events", "location", "sense_latest"):
        assert rows(f"select count(*) from {table}") == [(0,)]
    assert rows("select name from places") == [("Home",)]
    assert rows("select name from wifi_names") == [("Home",)]
    assert list(data.iterdir()) == [store_path.parent]
    assert list(store_path.parent.iterdir()) == [store_path]

print("PASS app-only sensing, inference privacy, freshness, and retention")
