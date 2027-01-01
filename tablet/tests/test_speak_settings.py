"""Speaking-up settings through the mounted phone routes and speech gate."""
import os
import tempfile
from contextlib import closing
from datetime import datetime, timedelta, timezone
from itertools import product
from pathlib import Path

tmp = tempfile.TemporaryDirectory()
os.environ.update(
    HOME=tmp.name,
    RIVIA_HOME=tmp.name,
    RIVIA_DIR=tmp.name,
    RIVIA_DOTDIR=tmp.name,
    RIVIA_DB=os.path.join(tmp.name, "auth.db"),
    RIVIA_ADMIN_TOKEN_PATH=os.path.join(tmp.name, "admin.token"),
    RIVIA_JWT_KEY="speak-settings-test-only-signing-key",
    RIVIA_TRUST_KILL="0",
)

import _paths
_paths.add_code_to_path()

from starlette.testclient import TestClient
import rivia_auth as auth
import rivia_routines as routines
import rivia_server
import rivia_speak as speak
import rivia_speak_app as phone


def speech_mode(at, **flags):
    routines.set_presence(live=False, audio_on=False, door="app_button", now=at,
                          **{"headphones": True, **flags})
    return speak.may_speak(at)["mode"]


def local(hour, minute=0):
    return datetime(2026, 12, 15, hour, minute)


defaults = {
    "ok": True, "quiet_start": "23:30", "quiet_end": "09:00", "ringer_silent_blocks": True,
    "foreground_skip_in_call": True, "foreground_skip_dnd": True,
}
routes = [route for route in rivia_server.phone_routes() if route.path in (phone.SCREEN_PATH, phone.SETTINGS_PATH)]
assert {route.path for route in routes} == {phone.SCREEN_PATH, phone.SETTINGS_PATH}
assert phone.handle_get(door="chat")[0] == 403
assert phone.handle_post({"quiet_start": "00:00"}, door="chat")[0] == 403

with TestClient(auth.build_app(extra_routes=routes)) as client:
    headers = {"Authorization": "Bearer " + auth.mint_door_token("app", 1)["token"]}
    admin_headers = {"Authorization": "Bearer " + auth.mint_door_token("admin", 1)["token"]}
    for denied_headers, status in (({}, 401), (admin_headers, 403)):
        assert client.get(phone.SCREEN_PATH, headers=denied_headers).status_code == status
        assert client.post(phone.SETTINGS_PATH, headers=denied_headers, json={}).status_code == status
    assert client.post(phone.SCREEN_PATH, headers=headers, json={}).status_code == 405
    assert client.get(phone.SETTINGS_PATH, headers=headers).status_code == 405
    response = client.get(phone.SCREEN_PATH, headers=headers)
    assert response.status_code == 200 and response.json() == defaults
    assert client.post(phone.SETTINGS_PATH, headers=headers, json={}).json() == defaults
    assert not Path(routines.db_path()).exists()

    for body in (
        [], {"unknown": True}, {"quiet_start": "9:00"}, {"quiet_start": "24:00"},
        {"quiet_start": "12:00", "quiet_end": "09:60"}, {"quiet_end": "09:00\n"},
        {"quiet_end": 900}, {"quiet_start": None}, {"ringer_silent_blocks": 0},
        {"ringer_silent_blocks": "false"}, {"ringer_silent_blocks": None},
        {"foreground_skip_in_call": 0}, {"foreground_skip_dnd": "false"},
    ):
        assert client.post(phone.SETTINGS_PATH, headers=headers, json=body).status_code == 400
    assert client.post(phone.SETTINGS_PATH, headers=headers, content="{").status_code == 400
    assert client.get(phone.SCREEN_PATH, headers=headers).json() == defaults
    assert not Path(routines.db_path()).exists()

    speak.enqueue("Topic", "Reason", "goal", 1)
    response = client.post(phone.SETTINGS_PATH, headers=headers,
                           json={"quiet_start": "13:00", "quiet_end": "14:00"})
    assert response.status_code == 200
    assert response.json() == {**defaults, "quiet_start": "13:00", "quiet_end": "14:00"}
    assert speech_mode(local(12, 59)) == "speak"
    assert speech_mode(local(13)) == "wait"
    assert speech_mode(datetime(2026, 12, 15, 18, tzinfo=timezone.utc)) == "wait"
    assert speech_mode(local(14)) == "speak"

    response = client.post(phone.SETTINGS_PATH, headers=headers,
                           json={"quiet_start": "22:00", "quiet_end": "06:00"})
    crossing = {**defaults, "quiet_start": "22:00", "quiet_end": "06:00"}
    assert response.status_code == 200 and response.json() == crossing
    assert client.get(phone.SCREEN_PATH, headers=headers).json() == crossing
    assert speech_mode(local(21, 59)) == "speak"
    assert speech_mode(local(22)) == "wait"
    assert speech_mode(local(0)) == "wait"
    assert speech_mode(local(5, 59)) == "wait"
    assert speech_mode(local(6)) == "speak"

    response = client.post(phone.SETTINGS_PATH, headers=headers, json={"quiet_end": "22:00"})
    assert response.status_code == 200 and response.json() == {**crossing, "quiet_end": "22:00"}
    for hour in (0, 12, 22):
        assert speech_mode(local(hour)) == "speak"
    assert speech_mode(local(22), ringer_silent=True) == "notify"
    response = client.post(phone.SETTINGS_PATH, headers=headers, json={"ringer_silent_blocks": False})
    final = {**crossing, "quiet_end": "22:00", "ringer_silent_blocks": False}
    assert response.status_code == 200 and response.json() == final
    assert client.get(phone.SCREEN_PATH, headers=headers).json() == final
    assert speech_mode(local(22), ringer_silent=True) == "speak"
    assert speech_mode(local(22), ringer_silent=True, headphones=False) == "notify"

    for skip_call, skip_dnd in product((True, False), repeat=2):
        overrides = {"foreground_skip_in_call": skip_call, "foreground_skip_dnd": skip_dnd}
        for key, value in overrides.items():
            response = client.post(phone.SETTINGS_PATH, headers=headers, json={key: value})
            assert response.status_code == 200
        response = client.get(phone.SCREEN_PATH, headers=headers)
        assert response.json() == {**final, **overrides}
        for app_open, in_call, dnd in product((True, False), repeat=3):
            blocked = (in_call and (skip_call or not app_open)) or (dnd and (skip_dnd or not app_open))
            assert speech_mode(local(12), app_open=app_open, in_call=in_call, dnd=dnd) == (
                "wait" if blocked else "speak"
            )

    assert speech_mode(local(12), app_open=True, in_call=True, dnd=True) == "speak"
    expired = local(12) + timedelta(seconds=routines.PRESENCE_TTL_S)
    assert speak.may_speak(expired)["mode"] == "wait"

with closing(routines._open_ro()) as db:
    assert dict(db.execute("select key, value from meta where key like 'speak_%'")) == {
        "speak_quiet_start": "22:00", "speak_quiet_end": "22:00", "speak_ringer_silent_blocks": "False",
        "speak_foreground_skip_in_call": "False", "speak_foreground_skip_dnd": "False",
    }

print("PASS speaking-up settings and app-token routes")
