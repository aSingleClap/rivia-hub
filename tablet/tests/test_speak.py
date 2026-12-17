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
os.environ.update(
    RIVIA_DIR=tmp.name,
    RIVIA_HOME=tmp.name,
    RIVIA_DOTDIR=tmp.name,
    RIVIA_DB=os.path.join(tmp.name, "auth.db"),
    RIVIA_ADMIN_TOKEN_PATH=os.path.join(tmp.name, "admin.token"),
    RIVIA_TRUST_KILL="0",
)
import rivia_connectors_app as phone
import rivia_registry as registry
import rivia_routines as routines
import rivia_speak as speak
import rivia_taint as taint

now = routines._now(datetime(2026, 12, 15, 12))


def present(at=now, **flags):
    body = {"live": False, "audio_on": False, "headphones": True, **flags}
    assert phone.handle_presence(body, now=at)[0] == 200


def mode(at=now):
    return speak.may_speak(at)["mode"]


assert speak.context(now=now) == {"waiting": 0, "held": 0, "mode": "wait"}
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
speak.toggles.set_switch("speak.on_own", False, door="app_button")
assert mode() == "wait"
speak.toggles.set_switch("speak.on_own", True, door="app_button")
assert mode() == "speak"
assert set(speak.NEVER_WITHOUT_JORDAN) == {
    "send_as_jordan", "spend_money", "delete_data", "calendar_change",
    "edit_code", "edit_settings", "edit_rules", "edit_mood",
}
for action in speak.NEVER_WITHOUT_JORDAN:
    assert speak.may_speak(now, action=action) == {
        "mode": "wait", "why": speak.NEVER_WITHOUT_JORDAN[action] + " requires Jordan"}
assert speak.may_speak(now, action="unknown") == {"mode": "wait", "why": "unknown action"}
with patch.object(speak.rules, "evaluate", side_effect=RuntimeError):
    assert mode() == "wait"
rule = dict(id=1, kind="hard", text="Only when asked", check={"type": "only_when_asked", "tool": "my_talk_queue"})
with patch.object(speak.rules, "list_rules", return_value=[rule]):
    assert mode() == "wait"
rule["check"]["type"] = "needs_confirm"
with patch.object(speak.rules, "list_rules", return_value=[rule]):
    assert mode() == "wait"
for why in ("", "   "):
    try:
        speak.enqueue("topic", why, "goal", 1)
        raise AssertionError("blank reason accepted")
    except ValueError:
        pass
try:
    speak.enqueue("topic", "reason", "", 1)
    raise AssertionError("missing source accepted")
except ValueError:
    pass
assert not Path(routines.db_path()).exists()

folder = Path(tmp.name, "daily_notes")
folder.mkdir()
meta = dict(name=folder.name, label="Daily notes", summary="Read daily notes", version="1.0.0",
            connector=None, author="claude-code", schedule={"daily_at": "10:00"},
            runs={"type": "tool", "tool": "my_tools", "args": {}})
for extra in ({}, {"speak": False}, {"speak": True}, {"speak": 1}):
    (folder / "routine.json").write_text(json.dumps({**meta, **extra}))
    errors = routines.check_routine(str(folder))
    assert bool(errors) == (type(extra.get("speak")) is int), errors

routines.add_note("silent", "silent", speak_ok=True)
assert not registry.my_talk_queue()
routines.add_note("daily", "a" * 150, speak=True, now=now)
assert speak.context(now=now) == {"waiting": 1, "held": 0, "mode": "speak"}
assert phone.handle_talk({"action": "ignored", "ids": [1]}, door="chat")[0] == 403
assert phone.handle_talk({"action": "ignored", "ids": [True]})[0] == 400
assert phone.handle_talk({"action": "ignored", "ids": [1]}, now=now)[1]["updated"] == 1
present(now + 1799, app_open=True)
assert mode(now + 1799) == "notify"
present(now + 1800)
assert mode(now + 1800) == "notify"
present(now + 1800, live_open=True)
assert speak.context(now=now + 1800, preview=True)["mode"] == "speak"
assert mode(now + 1800) == "speak" and mode(now + 1801) == "speak"  # claimed: now waiting to be said once
# The claimed retry makes the topic readable again (it is said once); a later ignore can't retry it again.
assert len(registry.my_talk_queue()[0]["topic"]) == 120


def ignored_topic():
    topic = speak.enqueue("topic", "reason", "reminder", "abc", now=now)
    speak.acknowledge("ignored", [topic], now=now)
    return topic


def test_fresh_after_retry():
    old = ignored_topic()
    present(now + 1800, app_open=True)
    assert mode(now + 1800) == "speak"
    fresh = speak.enqueue("fresh", "reason", "goal", 1)
    present(now + 1801)
    # the old topic's retry was claimed at +1800, so it is readable again beside the fresh one
    assert speak.context(now=now + 1801) == {"waiting": 2, "held": 0, "mode": "speak"}
    assert [row["id"] for row in registry.my_talk_queue()] == [old, fresh]
    assert not any(speak._summary())


def test_asked_then_read():
    topic = ignored_topic()
    assert not registry.my_talk_queue()
    assert speak.acknowledge("asked", [topic]) == 1
    assert [row["id"] for row in registry.my_talk_queue()] == [topic]
    assert not registry.my_talk_queue()


def test_reignore_keeps_retry():
    topic = ignored_topic()
    present(now + 1800, app_open=True)
    assert mode(now + 1800) == "speak"
    speak.acknowledge("ignored", [topic], now=now + 1800)
    present(now + 3600, app_open=True)
    assert mode(now + 3600) == "notify"
    speak.acknowledge("asked", [topic])
    speak.acknowledge("ignored", [topic], now=now + 1800)
    assert mode(now + 3600) == "notify"
    speak.acknowledge("told", [topic])


def test_retried_topic_is_read_once():
    topic = ignored_topic()
    present(now + 1800, app_open=True)
    assert mode(now + 1800) == "speak"
    assert [row["id"] for row in registry.my_talk_queue()] == [topic]
    assert not registry.my_talk_queue()


def test_independent_retries():
    first, second = ignored_topic(), ignored_topic()
    speak.acknowledge("ignored", [second], now=now + 60)
    present(now + 1800, live_open=True)
    assert mode(now + 1800) == "speak"          # first's window opens (second was ignored 60 s later)
    assert [row["id"] for row in registry.my_talk_queue()] == [first]
    assert mode(now + 1801) == "notify"         # second still inside its own 30 minutes
    assert mode(now + 1860) == "speak"          # second's own window, not blocked by first
    assert [row["id"] for row in registry.my_talk_queue()] == [second]


test_fresh_after_retry()
test_asked_then_read()
test_reignore_keeps_retry()
test_retried_topic_is_read_once()
test_independent_retries()
taint.clear()
speak.enqueue("outside", "reason", "routine", 1, untrusted=True)
assert not taint.is_tainted(now)
with patch.object(routines, "NOW", return_value=now):
    assert registry.my_talk_queue()[0]["untrusted"]
assert taint.is_tainted(now + 599) and not taint.is_tainted(now + 600)
taint.clear()
routines.add_note("goal", "progress", speak=True, source="goal")
assert registry.my_talk_queue()[0]["source"] == "goal"
(folder / "routine.json").write_text(json.dumps({**meta, "speak": True}))
routines.load_routines(tmp.name)
with patch.object(routines, "_local_completion", return_value="news"), \
        patch.object(registry, "call_tool_guarded", return_value={"ok": True, "data": "news"}):
    routines.clear_presence()
    with patch.object(routines, "_is_enabled", return_value=True):
        assert routines.tick(datetime(2026, 12, 15, 10))[0]["status"] == "ok"
    assert not registry.my_talk_queue()
    routines.write_notes()
with speak.rules.origin_context("routine"):
    assert registry.my_talk_queue() == []
assert registry.my_talk_queue()[0]["source"] == "routine"
print("PASS Phase 2a talk queue and proactive speech gate")
