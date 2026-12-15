"""Phase 2a. All state and times are local to this test."""
import json
import os
import tempfile
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import _paths
_paths.add_code_to_path()

tmp = tempfile.TemporaryDirectory()
os.environ.update(RIVIA_DIR=tmp.name, RIVIA_HOME=tmp.name, RIVIA_DOTDIR=tmp.name, RIVIA_TRUST_KILL="0")
import rivia_apps_app as phone
import rivia_registry as registry
import rivia_routines as routines
import rivia_speak as speak

now = routines._now(datetime(2026, 12, 15, 12))


def present(at=now, **flags):
    body = {"live": False, "audio_on": False, "headphones": True, **flags}
    assert phone.handle_presence(body, now=at)[0] == 200


def mode(at=now):
    return speak.may_speak(at)["mode"]


assert speak.context(now=now) == {"waiting": 0, "mode": "wait"}
assert not registry.my_talk_queue()
assert mode() == "wait"
for key in ("location", "ssid", "wifi", "latitude", "unknown"):
    assert phone.handle_presence({"live": False, "audio_on": True, key: True})[0] == 400
assert phone.handle_presence({"live": False, "audio_on": True, "in_call": 1})[0] == 400
for hour, minute, expected in [(23, 29, "speak"), (23, 30, "wait"), (0, 0, "wait"), (8, 59, "wait"), (9, 0, "speak")]:
    at = datetime(2026, 12, 15, hour, minute)
    present(at)
    assert mode(at) == expected
for flag in ("in_call", "dnd", "quiet_place", "ringer_silent", "headphones"):
    present(**{flag: flag != "headphones"})
    assert mode() == ("wait" if flag in ("in_call", "dnd") else "notify")
present()
assert mode(now + 119) == "speak" and mode(now + 120) == "wait"
with patch.dict(os.environ, RIVIA_TRUST_KILL="1"):
    assert mode() == "wait"
with patch.object(speak.toggles, "runs", return_value=False):
    assert mode() == "wait"
assert set(speak.NEVER_WITHOUT_JORDAN) == {
    "send_as_jordan", "spend_money", "delete_data", "calendar_change",
    "edit_code", "edit_settings", "edit_rules", "edit_mood",
}
for action in speak.NEVER_WITHOUT_JORDAN:
    assert speak.may_speak(now, action=action)["mode"] == "wait"
rule = dict(id=1, kind="hard", text="Only when asked", check={"type": "only_when_asked", "tool": "my_talk_queue"})
with patch.object(speak.rules, "list_rules", return_value=[rule]):
    assert mode() == "wait"
try:
    speak.enqueue("topic", "reason", "", 1)
    raise AssertionError("missing source accepted")
except ValueError:
    pass
assert not Path(routines.db_path()).exists()

folder = Path(tmp.name, "daily_notes")
folder.mkdir()
meta = dict(name=folder.name, label="Daily notes", summary="Read daily notes", version="1.0.0",
            plugin=None, author="claude-code", schedule={"daily_at": "10:00"},
            runs={"type": "tool", "tool": "my_tools", "args": {}})
for extra in ({}, {"speak": False}, {"speak": True}, {"speak": 1}):
    (folder / "routine.json").write_text(json.dumps({**meta, **extra}))
    errors = routines.check_routine(str(folder))
    assert bool(errors) == (type(extra.get("speak")) is int), errors

routines.add_note("silent", "silent", speak_ok=True)
assert not registry.my_talk_queue()
routines.add_note("daily", "a" * 150, speak=True, now=now)
assert speak.context(now=now) == {"waiting": 1, "mode": "speak"}
assert phone.handle_talk({"action": "ignored", "ids": [1]}, door="chat")[0] == 403
assert phone.handle_talk({"action": "ignored", "ids": [True]})[0] == 400
assert phone.handle_talk({"action": "ignored", "ids": [1]}, now=now)[1]["updated"] == 1
present(now + 1799, app_open=True)
assert mode(now + 1799) == "notify"
present(now + 1800)
assert mode(now + 1800) == "notify"
present(now + 1800, live_open=True)
assert speak.context(now=now + 1800, preview=True)["mode"] == "speak"
assert mode(now + 1800) == "speak" and mode(now + 1801) == "notify"
assert len(registry.my_talk_queue()[0]["topic"]) == 120
assert not registry.my_talk_queue()
for action in ("asked", "told"):
    topic = speak.enqueue("topic", "reason", "reminder", "abc")
    speak.acknowledge("ignored", [topic])
    assert speak.acknowledge(action, [topic]) == 1
    assert not registry.my_talk_queue()
routines.add_note("goal", "progress", speak=True, source="goal")
assert registry.my_talk_queue()[0]["source"] == "goal"
(folder / "routine.json").write_text(json.dumps({**meta, "speak": True}))
routines.load_routines(tmp.name)
with patch.object(registry, "call_tool_guarded", return_value={"ok": True, "data": "news"}):
    routines._execute_routine(routines._ROUTINES[folder.name], now_ts=now)
with speak.rules.origin_context("routine"):
    assert registry.my_talk_queue() == []
assert registry.my_talk_queue()[0]["source"] == "routine"
print("PASS Phase 2a talk queue and proactive speech gate")
