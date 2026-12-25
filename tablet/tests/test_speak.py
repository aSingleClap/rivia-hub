"""Phase 2a. All state and times are local to this test."""
import json
import os
import tempfile
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

tmp = tempfile.TemporaryDirectory()
os.environ.update(
    HOME=tmp.name,
    RIVIA_DIR=tmp.name,
    RIVIA_HOME=tmp.name,
    RIVIA_DOTDIR=tmp.name,
    RIVIA_DB=os.path.join(tmp.name, "auth.db"),
    RIVIA_ADMIN_TOKEN_PATH=os.path.join(tmp.name, "admin.token"),
    RIVIA_TRUST_KILL="0",
)
import _paths
_paths.add_code_to_path()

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
# S5 (Dec 19, context Phase B): while he's driving, never "notify"; speak only through headphones or car audio.
import sys as _sys  # noqa: E402
import types as _types  # noqa: E402
_fake_ctx = _types.ModuleType("rivia_context")
_fake_ctx.current = lambda ts=None: {"motion": {"type": "in_vehicle", "since": now - 600}}
_sys.modules["rivia_context"] = _fake_ctx
try:
    present(headphones=False)
    assert mode() == "wait", "driving without headphones or car audio: wait, never notify"
    present(headphones=False, quiet_place=True)
    assert mode() == "wait", "driving beats the quiet-place notify"
    present(headphones=False, audio_on=True)
    assert mode() == "speak", "driving with car audio: speak"
    present()
    assert mode() == "speak", "driving with headphones: speak"
    _fake_ctx.current = lambda ts=None: {"motion": {"type": "walking", "since": now - 600}}
    present(headphones=False)
    assert mode() == "notify", "walking: the usual rules"

    def _boom(ts=None):
        raise RuntimeError("x")
    _fake_ctx.current = _boom
    assert mode() == "notify", "a broken context never blocks speaking up"
finally:
    _sys.modules.pop("rivia_context", None)
present()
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
for delay in (0, 1799, 1800, 3600, 7 * 86400):
    at = now + delay
    for flags in ({}, {"app_open": True}, {"live_open": True}):
        present(at, **flags)
        assert mode(at) == "wait"
        for preview in (True, False):
            assert speak.context(now=at, preview=preview) == {"waiting": 0, "held": 1, "mode": "wait"}
        assert not registry.my_talk_queue()
assert phone.handle_talk({"action": "asked", "ids": [1]})[1]["updated"] == 1
assert registry.my_talk_queue()[0]["topic"] == "a" * 150   # the whole note (T295), not the 120 characters the queue keeps


def ignored_topic():
    topic = speak.enqueue("topic", "reason", "reminder", "abc", now=now)
    speak.acknowledge("ignored", [topic], now=now)
    return topic


def test_fresh_with_held_topic():
    old = ignored_topic()
    fresh = speak.enqueue("fresh", "reason", "goal", 1)
    present(now + 1801, app_open=True)
    assert speak.context(now=now + 1801) == {"waiting": 1, "held": 1, "mode": "speak"}
    assert [row["id"] for row in registry.my_talk_queue()] == [fresh]
    assert speak.context(now=now + 1801) == {"waiting": 0, "held": 1, "mode": "wait"}
    assert not registry.my_talk_queue()
    assert speak.acknowledge("asked", [old]) == 1
    assert [row["id"] for row in registry.my_talk_queue()] == [old]
    assert not registry.my_talk_queue()


test_fresh_with_held_topic()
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

# drop_waiting and has_waiting (used when muting or closing follow-ups)
f1 = speak.enqueue("Follow-up one", "followup topic", "reminder", "followup:1", now=now)
f2 = speak.enqueue("Follow-up two", "followup topic", "reminder", "followup:2", now=now)
other = speak.enqueue("Other reminder", "other", "reminder", "other:1", now=now)
assert speak.has_waiting(source="reminder", source_id="followup:1")
assert speak.drop_waiting(source="reminder", source_id="followup:1") == 1
assert not speak.has_waiting(source="reminder", source_id="followup:1")
assert speak.drop_waiting(source="reminder", source_id="followup:1") == 0
speak.acknowledge("ignored", [f2], now=now)
assert speak.drop_waiting(source="reminder", source_ids=["followup:2", "followup:3"]) == 1
assert [row["id"] for row in registry.my_talk_queue()] == [other]

# T182: delivery-time checks in my_talk_queue and speak.context (speak.on_own, kill switch, quiet hours, driving, mutes)
import sqlite3 as _sqlite3  # noqa: E402
import rivia_followups as fu  # noqa: E402

# 1. speak.on_own off stops both notification (context) and my_talk_queue without losing waiting items
q_sw = speak.enqueue("Switch test", "reason", "goal", "sw1", now=now)
present(now)
assert speak.context(now=now) == {"waiting": 1, "held": 0, "mode": "speak"}
speak.toggles.set_switch("speak.on_own", False, door="app_button")
assert speak.context(now=now) == {"waiting": 0, "held": 0, "mode": "wait"}, "speak.on_own off hides waiting & stops notify"
assert speak.read_waiting(now=now) == [], "speak.on_own off blocks my_talk_queue"
speak.toggles.set_switch("speak.on_own", True, door="app_button")
assert speak.context(now=now) == {"waiting": 1, "held": 0, "mode": "speak"}, "turning speak.on_own back on restores waiting"
assert [r["id"] for r in speak.read_waiting(now=now)] == [q_sw], "turning speak.on_own back on delivers waiting item"

# 2. Kill switch stops both notification and my_talk_queue without losing waiting items
q_kill = speak.enqueue("Kill test", "reason", "goal", "k1", now=now)
with patch.dict(os.environ, RIVIA_TRUST_KILL="1"):
    assert speak.context(now=now) == {"waiting": 0, "held": 0, "mode": "wait"}
    assert speak.read_waiting(now=now) == []
assert [r["id"] for r in speak.read_waiting(now=now)] == [q_kill]

# 3. Quiet hours stop notifications (mode=wait), while my_talk_queue still delivers when Jordan starts a talk
quiet_at = routines._now(datetime(2026, 12, 15, 23, 45))
q_quiet = speak.enqueue("Quiet test", "reason", "goal", "q1", now=now)
present(quiet_at, headphones=False)
assert speak.context(now=quiet_at) == {"waiting": 1, "held": 0, "mode": "wait"}, "quiet hours stop notification"
assert [r["id"] for r in speak.read_waiting(now=quiet_at)] == [q_quiet], "quiet hours still allow my_talk_queue when he talks"

# 4. Driving without headphones/audio stops notifications (mode=wait), while my_talk_queue still delivers
_fake_ctx2 = _types.ModuleType("rivia_context")
_fake_ctx2.current = lambda ts=None: {"motion": {"type": "in_vehicle", "since": now - 300}}
_sys.modules["rivia_context"] = _fake_ctx2
try:
    q_drv = speak.enqueue("Drive test", "reason", "goal", "d1", now=now)
    present(now, headphones=False, audio_on=False)
    assert speak.context(now=now) == {"waiting": 1, "held": 0, "mode": "wait"}, "driving stops notification"
    assert [r["id"] for r in speak.read_waiting(now=now)] == [q_drv], "driving still allows my_talk_queue when he talks"
finally:
    _sys.modules.pop("rivia_context", None)

# 5. Delivery-time recheck of item mute & checkin_on even when a row is already sitting in talk_queue
t_m = routines._now(datetime(2026, 12, 16, 10, 0))
item_m = fu.add("topic", "Mute at delivery", due_at="2026-12-16", now=t_m - 60)
present(t_m, headphones=False)
assert len(fu.tick(now=t_m)) == 1
assert speak.context(now=t_m) == {"waiting": 1, "held": 0, "mode": "notify"}
# Simulate direct DB mute (without drop_waiting) to prove delivery-time gate catches it in both context and read_waiting
with _sqlite3.connect(routines.db_path()) as _c:
    _c.execute("update followups set muted_until=-1 where id=?", (item_m["id"],))
assert speak.context(now=t_m) == {"waiting": 0, "held": 0, "mode": "wait"}, "muted item excluded from notification"
assert speak.read_waiting(now=t_m) == [], "muted item dropped at my_talk_queue delivery"
assert [x for x in fu.list_followups(now=t_m) if x["id"] == item_m["id"]][0]["raised_count"] == 0, "dropped muted item not counted"

# 6. Presence sensing off -> normal turn context(preview=False) counts as morning app open once, preview=True does not
t_turn = routines._now(datetime(2026, 12, 17, 9, 15))
p_turn = fu.add("promise", "Turn open promise", due_at="2026-12-17", now=t_turn - 3600)
routines.clear_presence()
speak.toggles.set_switch("ctx.presence", False, door="app_button")
try:
    assert speak.context(preview=True, now=t_turn) == {"waiting": 0, "held": 0, "mode": "wait"}, "preview=True does not start check-in"
    ctx_turn = speak.context(preview=False, now=t_turn)
    assert ctx_turn["waiting"] == 1 and ctx_turn["mode"] == "wait", f"normal turn queues morning check-in: {ctx_turn}"
    delivered = speak.read_waiting(now=t_turn + 10)
    assert len(delivered) == 1 and "Turn open promise" in delivered[0]["topic"], delivered
    assert speak.context(preview=False, now=t_turn + 60)["waiting"] == 0, "never a second check-in the same day"
finally:
    speak.toggles.set_switch("ctx.presence", True, door="app_button")

print("PASS Phase 2a talk queue and proactive speech gate")
