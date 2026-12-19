"""Context awareness A2: triggers engine, 3-level ladder, Rivia's three tools, phone routes.

Everything runs on a throwaway RIVIA_DIR. The ctx and triggers switches and rivia_context (group 1) are faked here,
so this suite does not depend on Claude Code's switch ids or Codex's rivia_context.
    python test_triggers.py
"""
import inspect
import os
import re
import sys
import tempfile
import types
from datetime import datetime
from unittest.mock import patch

TMP = tempfile.mkdtemp()
DOT = os.path.join(TMP, "dot")
os.makedirs(DOT, mode=0o700)
os.environ.update(
    HOME=TMP,
    RIVIA_DIR=TMP,
    RIVIA_HOME=TMP,
    RIVIA_DOTDIR=DOT,
    RIVIA_DB=os.path.join(TMP, "auth.db"),
    RIVIA_ADMIN_TOKEN_PATH=os.path.join(TMP, "admin.token"),
    RIVIA_TRUST_KILL="0",
)
os.environ.pop("RIVIA_CONNECTORS_DIR", None)
os.environ.pop("RIVIA_APPS_DIR", None)

import _paths  # noqa: E402  tests/_paths.py: the one place tests learn where the code is
_paths.add_code_to_path()

import rivia_registry as registry  # noqa: E402
import rivia_speak as speak  # noqa: E402
import rivia_taint as taint  # noqa: E402
import rivia_time as rtime  # noqa: E402
import rivia_toggles as toggles  # noqa: E402
import rivia_triggers as trg  # noqa: E402
import rivia_triggers_app as app  # noqa: E402

FAILED = 0
FAIL_LABELS = []
CHECKS = 0


def ok(cond, label):
    global FAILED, CHECKS
    CHECKS += 1
    if cond:
        print("  ok ·", label)
    else:
        print("FAIL ·", label)
        FAILED += 1
        FAIL_LABELS.append(label)


# ---------- fakes: switches, rivia_context (group 1), the talk queue ----------

SWITCHES = {"ctx": True, "triggers": True}
_real_runs = toggles.runs


def fake_runs(piece_id):
    if piece_id in ("ctx", "triggers"):
        return SWITCHES.get(piece_id, False)
    return _real_runs(piece_id)


toggles.runs = fake_runs

CTX = {"level": 1, "update_calls": []}
SNAP = {}


def _get_settings():
    return {"keep_days": 30, "trigger_level": CTX["level"]}


def _update_settings(changes, door=None):
    CTX["update_calls"].append((dict(changes), door))
    if "trigger_level" in changes:
        CTX["level"] = changes["trigger_level"]
    return _get_settings()


fake_ctx = types.ModuleType("rivia_context")
fake_ctx.get_settings = _get_settings
fake_ctx.trigger_level = lambda: CTX["level"]   # the tablet-internal read rivia_triggers uses (Dec 19)
fake_ctx.update_settings = _update_settings
fake_ctx.current = lambda now=None: dict(SNAP)
sys.modules["rivia_context"] = fake_ctx

QUEUE = []


def fake_enqueue(topic, why, source, source_id, *, now=None, con=None, untrusted=False):
    QUEUE.append({"topic": topic, "why": why, "source": source, "source_id": source_id, "now": now})
    return len(QUEUE)


_REAL_ENQUEUE = speak.enqueue
# The talk queue's CHECK only allows routine/goal/checkin/reminder: prove a trigger's real firing is accepted
# (Claude Code, Dec 19; the fake below would hide a rejected source).
_qid = _REAL_ENQUEUE(topic="t" * 120, why="trigger: probe", source="routine", source_id="trigger:1")
assert isinstance(_qid, int) and _qid > 0, "the real talk queue accepts a trigger firing"
speak.enqueue = fake_enqueue
MODE = ["notify"]
speak.may_speak = lambda now=None, **kw: {"mode": MODE[0], "why": "test"}


def reset(level=1):
    """A clean triggers.db, switches on, no snapshot, level as given."""
    try:
        os.remove(trg.db_path())
    except FileNotFoundError:
        pass
    SWITCHES.update(ctx=True, triggers=True)
    CTX["level"] = level
    CTX["update_calls"].clear()
    SNAP.clear()
    QUEUE.clear()
    MODE[0] = "notify"
    taint.clear()


def at(day, hour, minute=0):
    return datetime(2026, 12, day, hour, minute, tzinfo=rtime.TZ).timestamp()


MON = at(21, 7, 30)           # Monday Dec 21 2026, 07:30
assert rtime.dt(MON).weekday() == 0
CREATED = at(21, 6, 0)


def make_time(at_text="07:30", days=("mon",), **kw):
    kw.setdefault("now", CREATED)
    return trg.add("Morning", "time", {"days": list(days), "at": at_text}, "Ask how the morning is going", **kw)


def make_change(signal="headphones", to=True, for_min=0, name="Headphones", **kw):
    kw.setdefault("now", CREATED)
    kw.setdefault("cooldown_s", 600)
    return trg.add(name, "change", {"signal": signal, "to": to, "for_min": for_min}, "Offer a podcast", **kw)


def raises(fn, *a, **kw):
    try:
        fn(*a, **kw)
    except trg.TriggerError as e:
        return e.code
    return None


# =============================================================================
print("1. Validation of a trigger (kinds, ranges, texts, cooldowns)")
# =============================================================================
reset()
ok(trg.normalize_when("time", {"days": ["Wed", "mon"], "at": "07:05"}) == {"days": ["mon", "wed"], "at": "07:05"},
   "time trigger: days are lowered, ordered Monday first, at kept")
ok(raises(trg.normalize_when, "time", {"days": [], "at": "07:00"}) == "bad_request", "no days refused")
ok(raises(trg.normalize_when, "time", {"days": ["funday"], "at": "07:00"}) == "bad_request", "unknown day refused")
ok(raises(trg.normalize_when, "time", {"days": ["mon"], "at": "7:00"}) == "bad_request", "at must be HH:MM")
ok(raises(trg.normalize_when, "time", {"days": ["mon"], "at": "24:00"}) == "bad_request", "24:00 refused")
ok(raises(trg.normalize_when, "time", {"days": ["mon"], "at": "07:00", "place": "home"}) == "bad_request",
   "an extra key (like a place) is refused on a time trigger")
ok(trg.normalize_when("change", {"signal": "dnd", "to": False}) == {"signal": "dnd", "to": False, "for_min": 0},
   "change trigger: for_min defaults to 0")
ok(trg.normalize_when("change", {"signal": "headphones", "to": True, "for_min": 120})["for_min"] == 120,
   "for_min 120 is allowed")
for bad_for in (121, -1, True, 1.5, "5"):
    ok(raises(trg.normalize_when, "change", {"signal": "headphones", "to": True, "for_min": bad_for}) == "bad_request",
       "for_min %r refused" % (bad_for,))
ok(raises(trg.normalize_when, "change", {"signal": "gps", "to": True}) == "bad_request", "unknown signal refused")
for raw_signal in ("location", "ssid", "wifi", "speed", "latitude"):
    ok(raises(trg.normalize_when, "change", {"signal": raw_signal, "to": True}) == "bad_request",
       "raw signal %s is not a trigger signal" % raw_signal)
ok(raises(trg.normalize_when, "change", {"signal": "dnd", "to": "yes"}) == "bad_request", "to must be a real bool")
ok(raises(trg.normalize_when, "place", {"place": "home"}) == "bad_request", "no place triggers in Phase A")
for flag in trg.PRESENCE_FLAGS:
    ok(trg.normalize_when("change", {"signal": flag, "to": True})["signal"] == flag, "signal %s allowed" % flag)
ok(raises(trg.add, "", "time", {"days": ["mon"], "at": "07:00"}, "x") == "bad_request", "blank name refused")
ok(raises(trg.add, "n" * 61, "time", {"days": ["mon"], "at": "07:00"}, "x") == "bad_request", "name over 60 refused")
ok(raises(trg.add, "n", "time", {"days": ["mon"], "at": "07:00"}, "t" * 121) == "bad_request", "text over 120 refused (the talk queue limit)")
ok(trg.add("n", "time", {"days": ["mon"], "at": "07:00"}, "t" * 120)["then_text"] == "t" * 120, "text of 120 is fine")
ok(raises(trg.add, "n", "time", {"days": ["mon"], "at": "07:00"}, "x", cooldown_s=599) == "bad_request",
   "cooldown under 10 minutes refused")
ok(trg.add("n", "time", {"days": ["mon"], "at": "07:00"}, "x", cooldown_s=600)["cooldown_s"] == 600,
   "cooldown of exactly 10 minutes allowed")
ok(trg.add("n", "time", {"days": ["mon"], "at": "07:00"}, "x")["cooldown_s"] == 6 * 3600, "default cooldown is 6 hours")
ok(raises(trg.add, "n", "time", {"days": ["mon"], "at": "07:00"}, "x", cooldown_s=True) == "bad_request",
   "a bool is not a cooldown")
ok(raises(trg.add, "n", "time", {"days": ["mon"], "at": "07:00"}, "x", author="grok") == "bad_request", "bad author")
ok(trg.describe({"when_kind": "time", "when": {"days": list(trg.DAYS), "at": "08:00"}}) == "every day at 08:00",
   "describe: every day")
ok(trg.describe({"when_kind": "change", "when": {"signal": "headphones", "to": True, "for_min": 5}})
   == "when headphones turns on and stays so for 5 minutes", "describe: change with for_min")

# =============================================================================
print("2. Switches: ctx and triggers must both be on; an unknown id is off (S3)")
# =============================================================================
reset()
make_time()
SWITCHES["triggers"] = False
ok(trg.evaluate({}, None, MON) == [] and QUEUE == [], "triggers switch off: nothing fires")
SWITCHES.update(triggers=True, ctx=False)
ok(trg.evaluate({}, None, MON) == [] and QUEUE == [], "ctx switch off: nothing fires")
ok(trg.tick(MON) == [] and trg.on_event({"signal": "dnd", "value": True, "at": MON}, MON) == [] and QUEUE == [],
   "tick and on_event also do nothing with ctx off")
SWITCHES.update(ctx=True, triggers=True)
ok(trg._runs("a_switch_that_does_not_exist_zz") is False, "an unknown switch id counts as off")
with patch.object(toggles, "runs", side_effect=RuntimeError("boom")):
    ok(trg.is_on() is False and trg.evaluate({}, None, MON) == [], "a failing switch lookup counts as off, no raise")
ok([f["name"] for f in trg.evaluate({}, None, MON)] == ["Morning"], "with both on, the trigger fires")

# =============================================================================
print("3. Time triggers: day, minute, grace window, once per day")
# =============================================================================
reset()
tid = make_time()["id"]
ok(trg.evaluate({}, None, at(21, 7, 29)) == [], "one minute early: nothing")
ok(trg.evaluate({}, None, at(22, 7, 30)) == [], "a Tuesday: nothing (days = mon only)")
fired = trg.evaluate({}, None, MON)
ok(len(fired) == 1 and fired[0]["id"] == tid, "Monday 07:30: fires")
ok(QUEUE == [{"topic": "Ask how the morning is going", "why": "trigger: Morning", "source": "routine",
              "source_id": "trigger:%d" % tid, "now": MON}],
   "firing = rivia_speak.enqueue(topic, why='trigger: <name>', source='routine', source_id='trigger:<id>'): %s" % QUEUE)
ok(trg.evaluate({}, None, MON + 60) == [], "one minute later: already fired, no second firing")
row = trg.list_triggers(now=MON)[0]
ok(row["last_fired"] == MON and row["fired_today"] == 1, "last_fired and fired_today recorded")
reset()
make_time()
ok(len(trg.evaluate({}, None, at(21, 7, 39))) == 1, "a tick 9 minutes late still fires (a missed minute)")
reset()
make_time()
ok(trg.evaluate({}, None, at(21, 7, 41)) == [], "11 minutes late: never fires hours late")
reset()
make_time(now=at(21, 7, 31))
ok(trg.evaluate({}, None, at(21, 7, 33)) == [], "a trigger made after today's time waits for the next day")
reset()
make_time("07:30", days=("mon", "tue"))
trg.evaluate({}, None, MON)
ok(trg.list_triggers(include_declined=True, now=MON)[0]["fired_today"] == 1, "fired_today counts for the day it fired")
nxt = trg.evaluate({}, None, at(22, 7, 30))
ok(len(nxt) == 1, "the next scheduled day fires again (outside the cooldown)")
reset()
make_time("07:30", days=("mon",), cooldown_s=3600)
trg.evaluate({}, None, MON)
ok(trg.evaluate({}, None, MON + 1800) == [], "the same slot cannot re-fire")
reset()
make_time("07:30", days=("mon",), cooldown_s=3600)
SLOT2 = at(21, 7, 30)
ok(len(trg.evaluate({}, None, SLOT2)) == 1 and trg.evaluate({}, None, SLOT2 + 120) == [],
   "inside the cooldown a repeat is held")

reset()
fall = datetime(2026, 11, 1, 1, 30, tzinfo=rtime.TZ)
first_slot = fall.timestamp()
second_slot = fall.replace(fold=1).timestamp()
make_time("01:30", days=("sun",), cooldown_s=600, now=first_slot - 3600)
ok(second_slot - first_slot == 3600, "fall-back test covers both occurrences of 01:30")
ok(len(trg.tick(first_slot)) == 1, "fall-back Sunday fires at the first 01:30")
ok(trg.tick(second_slot) == [] and len(QUEUE) == 1, "fall-back Sunday cannot fire again at the second 01:30")

reset()
spring = datetime(2026, 3, 8, 3, 0, tzinfo=rtime.TZ).timestamp()
make_time("02:30", days=("sun",), cooldown_s=600, now=spring - 3600)
ok(trg.tick(spring - 60) == [], "spring-forward Sunday does not fire at 01:59")
ok(len(trg.tick(spring)) == 1, "the missing 02:30 fires at 03:00, the first valid minute")
ok(trg.tick(spring + 60) == [] and trg.tick(spring + 1800) == [] and len(QUEUE) == 1,
   "spring-forward Sunday fires just once, including at 03:30")

# =============================================================================
print("4. Change triggers: for_min, events, state that began before the trigger, once per stretch")
# =============================================================================
reset()
make_change("headphones", True, for_min=5)
T0 = at(21, 12, 0)
SNAP.update(headphones=True, since={"headphones": T0})
ok(trg.evaluate(dict(SNAP), None, T0 + 4 * 60) == [], "headphones on for 4 of 5 minutes: not yet")
ok(len(trg.evaluate(dict(SNAP), None, T0 + 5 * 60)) == 1, "headphones on for 5 minutes: fires")
ok(trg.evaluate(dict(SNAP), None, T0 + 30 * 60) == [], "the same stretch never fires twice")
SNAP.update(since={"headphones": T0 + 3600})
ok(len(trg.evaluate(dict(SNAP), None, T0 + 3600 + 6 * 60)) == 1, "a new stretch an hour later fires again (cooldown 10 min)")
reset()
make_change("headphones", True, for_min=0)
SNAP.update(headphones=False, since={"headphones": T0})
ok(trg.evaluate(dict(SNAP), None, T0 + 600) == [], "flag is false: no fire for a 'to true' trigger")
SNAP.clear()
SNAP.update(headphones=True, since={"headphones": CREATED - 3600})
ok(trg.evaluate(dict(SNAP), None, T0) == [], "headphones already on before the trigger existed: no fire")
SNAP.update(since={"headphones": CREATED + 60})
ok(len(trg.evaluate(dict(SNAP), None, T0)) == 1, "a change after the trigger was made fires")
reset()
make_change("dnd", False, for_min=0)
SNAP.clear()
SNAP.update(presence={"dnd": False, "headphones": True})
ok(len(trg.evaluate(dict(SNAP), {"signal": "dnd", "value": False, "at": T0}, T0)) == 1,
   "no 'since' known: a fresh matching event fires a for_min 0 trigger (nested presence dict also read)")
reset()
make_change("dnd", False, for_min=0)
SNAP.update(dnd=False)
ok(trg.evaluate(dict(SNAP), {"signal": "dnd", "value": True, "at": T0}, T0) == [], "an event for another value: no fire")
ok(trg.evaluate(dict(SNAP), None, T0) == [], "no since and no event: no fire (can't tell how long)")
reset()
make_change("headphones", True, for_min=5)
SNAP.update(headphones=True)
ok(trg.evaluate(dict(SNAP), {"signal": "headphones", "value": True, "at": T0}, T0) == [],
   "for_min above 0 never fires on an event alone")
reset()
make_change("headphones", True, for_min=0)
ok(trg.evaluate({"headphones": None, "since": {}}, None, T0) == [], "presence expired (None): no fire")
ok(trg.evaluate({}, None, T0) == [] and trg.evaluate(None, None, T0) == [], "empty or missing snapshot: no fire, no raise")
reset()
make_change("headphones", True, for_min=0, cooldown_s=3600)
SNAP.update(headphones=True, since={"headphones": CREATED + 60})
trg.evaluate(dict(SNAP), None, T0)
SNAP.update(since={"headphones": T0 + 600})
ok(trg.evaluate(dict(SNAP), None, T0 + 900) == [], "a new stretch inside the cooldown is held")
ok(len(trg.evaluate(dict(SNAP), None, T0 + 3601)) == 1, "once the cooldown is over, the waiting stretch fires")
reset()
make_change("headphones", True, for_min=0, now=at(21, 11, 0))
tid_off = trg.list_triggers()[0]["id"]
trg.set_status(tid_off, "off", now=at(21, 11, 1))
SNAP.update(headphones=True, since={"headphones": at(21, 11, 30)})
ok(trg.evaluate(dict(SNAP), None, T0) == [], "a switched-off trigger does not fire")
trg.set_status(tid_off, "on", now=at(21, 11, 45))
SNAP.update(since={"headphones": at(21, 11, 30)})
ok(trg.evaluate(dict(SNAP), None, T0) == [], "switched on later: a state from before it was switched on does not fire")

# =============================================================================
print("5. Caps: cooldown, 3 a day per trigger, 12 a day in all (S4)")
# =============================================================================
reset()
make_change("headphones", True, for_min=0, cooldown_s=600)
out = []
for i in range(5):
    start = at(21, 12, 0) + i * 1200
    SNAP.clear()
    SNAP.update(headphones=True, since={"headphones": start})
    out.append(len(trg.evaluate(dict(SNAP), None, start)))
ok(out == [1, 1, 1, 0, 0], "a trigger fires at most 3 times a day: %s" % out)
ok(trg.list_triggers(now=at(21, 13, 0))[0]["fired_today"] == 3, "fired_today = 3")
start = at(22, 12, 0)
SNAP.update(headphones=True, since={"headphones": start})
ok(len(trg.evaluate(dict(SNAP), None, start)) == 1, "the next day the count starts again")
reset()
for n in range(5):
    make_change("headphones", True, for_min=0, name="T%d" % n, cooldown_s=600)
counts = []
for i in range(3):
    start = at(21, 12, 0) + i * 1200
    SNAP.clear()
    SNAP.update(headphones=True, since={"headphones": start})
    counts.append(len(trg.evaluate(dict(SNAP), None, start)))
ok(counts == [5, 5, 2], "12 firings a day in all, then the rest wait: %s" % counts)
ok(len(QUEUE) == 12 and trg.caps(at(21, 13, 0))["fired_today"] == 12, "12 topics queued, caps screen shows 12")
start = at(21, 14, 0)
SNAP.update(since={"headphones": start})
ok(trg.evaluate(dict(SNAP), None, start) == [], "still capped later the same day")
start = at(22, 12, 0)
SNAP.update(since={"headphones": start})
ok(len(trg.evaluate(dict(SNAP), None, start)) == 5, "the next day all five fire again")
ok(trg.caps()["cooldown_default_s"] == 21600 and trg.caps()["cooldown_min_s"] == 600
   and trg.caps()["per_trigger_per_day"] == 3 and trg.caps()["per_day"] == 12, "caps constants as in the spec")

# =============================================================================
print("6. Driving waits until he stops unless it would be spoken (S5)")
# =============================================================================
reset()
make_change("headphones", True, for_min=0)
SNAP.update(headphones=True, since={"headphones": CREATED + 60}, motion="driving")
MODE[0] = "notify"
ok(trg.evaluate(dict(SNAP), None, T0) == [] and QUEUE == [], "driving and it would only be a notification: held")
ok(trg.list_triggers()[0]["last_fired"] is None, "a held trigger is not marked fired")
SNAP.update(motion="still")
ok(len(trg.evaluate(dict(SNAP), None, T0 + 300)) == 1, "after he stops it fires")
reset()
make_change("headphones", True, for_min=0)
SNAP.update(headphones=True, since={"headphones": CREATED + 60}, driving=True)
MODE[0] = "speak"
ok(len(trg.evaluate(dict(SNAP), None, T0)) == 1, "driving with headphones or car audio (spoken): allowed")
MODE[0] = "notify"

# =============================================================================
print("7. The talk queue is the only effect; failures and bad input never raise")
# =============================================================================
reset()
make_time()


def refuse_enqueue(*args, **kwargs):
    row = trg.list_triggers(now=MON)[0]
    ok(row["last_fired"] == MON and row["fired_today"] == 1 and trg.caps(MON)["fired_today"] == 1,
       "the trigger and global ledger are already committed when enqueue starts")
    raise ValueError("queue refused")


with patch.object(speak, "enqueue", side_effect=refuse_enqueue) as enqueue, patch.object(trg, "_log") as log:
    ok(trg.evaluate({}, None, MON) == [], "enqueue refusing: no queued firing reported, no raise")
    ok(log.call_count == 1 and "enqueue failed" in log.call_args.args[0], "enqueue failure is logged")
    ok(trg.evaluate({}, None, MON + 60) == [] and enqueue.call_count == 1,
       "the failed enqueue consumes the firing, with no retry on the next tick")
with patch.object(trg.store, "connect", side_effect=RuntimeError("disk")):
    ok(trg.evaluate({}, None, MON) == [] and trg.tick(MON) == [] and trg.on_event({}, MON) == [],
       "a broken database: evaluate, tick and on_event return [] and do not raise")
ok(trg.evaluate("not a dict", "not an event", "not a time") == [], "garbage arguments: [] and no raise")
reset()
make_time()
sys.modules["rivia_context"] = None  # rivia_context absent: the import fails
try:
    ok(len(trg.tick(MON)) == 1, "tick works with rivia_context absent (time triggers need no snapshot)")
    ok(trg.get_level() == 1 and raises(trg.set_level, 2) == "unavailable", "level defaults to 1; setting it says unavailable")
finally:
    sys.modules["rivia_context"] = fake_ctx
reset()
make_change("headphones", True, for_min=0)
SNAP.update(headphones=True, since={"headphones": CREATED + 60})
ok(len(trg.tick(T0)) == 1, "tick reads rivia_context.current and fires a change trigger")
reset()
make_change("dnd", True, for_min=0)
SNAP.update(dnd=True)
ok(len(trg.on_event({"signal": "dnd", "value": True, "at": T0}, T0)) == 1, "on_event evaluates after a change")

# =============================================================================
print("8. The ladder: levels 1, 2, 3 (S6)")
# =============================================================================
args = dict(name="Evening wind-down", when_kind="time", when={"days": ["mon", "tue"], "at": "21:00"},
            then_text="Ask if he wants a calm evening")
args = dict(args, now=CREATED)
reset(level=1)
r = trg.tool_suggest(**args)
ok(r.get("ok") is False and r.get("code") == "level_too_low", "level 1: suggest_trigger refused: %s" % r)
r = trg.tool_add(**args, author="rivia")
ok(r.get("ok") is False and r.get("code") == "level_too_low", "level 1: add_trigger as Rivia refused")
r = trg.tool_add(**args, author="jordan")
ok(r["ok"] and r["status"] == "suggested", "level 1: add_trigger for Jordan files it, waiting for his yes: %s" % r)
ok("approval in the app's triggers list" in r["say"], "Jordan's requested trigger names the app list for approval")
ok(trg.list_triggers()[0]["status"] == "suggested" and trg.list_triggers()[0]["author"] == "jordan",
   "it is stored as suggested, author jordan")
ok(trg.evaluate({}, None, at(21, 21, 0)) == [] and QUEUE == [], "a waiting trigger never fires")
reset(level=2)
r = trg.tool_suggest(**args)
ok(r["ok"] and r["status"] == "suggested", "level 2: suggest_trigger files a suggestion: %s" % r)
ok("approval in the app's triggers list" in r["say"], "the suggestion names the app list for approval")
ok(trg.list_triggers()[0]["status"] == "suggested" and trg.list_triggers()[0]["author"] == "rivia", "stored suggested by rivia")
r = trg.tool_add(**args, author="rivia")
ok(r.get("ok") is False and r.get("code") == "level_too_low" and "suggest" in r["say"],
   "level 2: add_trigger as Rivia refused, and points to suggesting")
ok(trg.evaluate({}, None, at(21, 21, 0)) == [], "a suggestion does nothing until Jordan says yes")
tid = trg.list_triggers()[0]["id"]
ok(trg.pending_suggestions(count_only=True) == 1, "it counts as waiting for the Approvals feed")
trg.set_status(tid, "approve", now=at(21, 20, 0))
ok(trg.list_triggers()[0]["status"] == "active", "his yes switches it on")
ok(len(trg.evaluate({}, None, at(21, 21, 0))) == 1, "now it fires")
reset(level=3)
r = trg.tool_add(**args, author="rivia", cooldown_min=10)
ok(r["ok"] and r["status"] == "active" and r["author"] == "rivia", "level 3: add_trigger as Rivia is active at once: %s" % r)
ok("Tell Jordan in this same reply" in r.get("note", ""), "the reply tells her to mention it in the same reply")
row = trg.list_triggers()[0]
ok(row["cooldown_s"] == 6 * 3600 and row["then_kind"] == "talk" and row["added_by_rivia"] is True,
   "cooldown raised to the 6 h default, talk only, marked added by Rivia")
trg.tool_add(**dict(args, name="B"), author="rivia", cooldown_min=24 * 60)
ok(max(t["cooldown_s"] for t in trg.list_triggers()) == 24 * 3600, "a longer cooldown is kept")
ok(trg.tool_add(**args, author="rivia", cooldown_min=None)["ok"], "third add today")
r = trg.tool_add(**args, author="rivia")
ok(r.get("code") == "daily_limit", "at most 3 triggers a day from her: %s" % r)
r = trg.tool_add(**args, author="jordan")
ok(r["ok"] and r["status"] == "suggested", "level 3: a trigger Jordan asked for still waits for his yes")
reset(level=3)
r = trg.tool_add("p", "place", {"place": "home"}, "x", author="rivia")
ok(r.get("ok") is False and r.get("code") == "bad_request", "level 3: no place triggers")
r = trg.tool_add("p", "time", {"days": ["mon"], "at": "07:00"}, "x" * 201, author="rivia")
ok(r.get("ok") is False, "level 3: bad input is refused with a reply, not an exception")
for i in range(trg.MAX_WAITING):
    trg.add("w%d" % i, "time", {"days": ["mon"], "at": "07:00"}, "x", author="rivia", status="suggested")
r = trg.tool_suggest(**args)
ok(r.get("code") == "too_many_waiting", "no more than 10 suggestions waiting at once: %s" % r)
ok(CTX["update_calls"] == [], "none of Rivia's tool calls above changed the level or any context setting")
reset(level=3)
SWITCHES["triggers"] = False
ok(trg.tool_add(**args, author="rivia") == {"ok": False, "code": "switched_off"}
   and trg.tool_suggest(**args) == {"ok": False, "code": "switched_off"} and trg.tool_my_triggers() == [],
   "switched off: the tools do nothing")
SWITCHES["triggers"] = True
ok(CTX["update_calls"] == [], "still no setting written")
for rivia_fn in (registry.my_triggers, registry.suggest_trigger, registry.add_trigger):
    ok("level" not in inspect.signature(rivia_fn).parameters, "%s has no level parameter" % rivia_fn.__name__)
ok(raises(trg.set_level, 3, door="chat") == "not_allowed" and raises(trg.set_level, 3, door="admin") == "not_allowed",
   "set_level refuses every door but app_button")
ok(CTX["update_calls"] == [], "and it did not write anything")
ok(trg.set_level(2) == 2 and CTX["update_calls"][-1] == ({"trigger_level": 2}, "app_button"),
   "Jordan's app button moves the level")
for bad in (0, 4, "2", True, None, 2.0):
    ok(raises(trg.set_level, bad) == "bad_request", "level %r refused" % (bad,))

# =============================================================================
print("9. Phone routes (app only): the list, the level, the caps, every action")
# =============================================================================
reset(level=1)
ok(app.SCREEN_PATH == "/phone/v1/screens/triggers" and app.SETTINGS_PATH == "/phone/v1/settings/triggers",
   "route paths")
ok(sorted(r.path for r in app.routes()) == [app.SCREEN_PATH, app.SETTINGS_PATH], "routes() registers both paths")
st, body = app.handle_get()
ok(st == 200 and body["ok"] and body["level"] == 1 and body["triggers"] == [] and body["caps"]["per_day"] == 12,
   "GET: list, level and caps")
ok(app.handle_get(door="chat")[0] == 403 and app.handle_get(door="admin")[0] == 403, "GET refuses other doors")
ok(app.handle_post({"action": "level", "level": 2}, door="chat")[0] == 403, "POST refuses the Rivia door")
ok(app.handle_post({"action": "level", "level": 2}, door="admin")[0] == 403, "POST refuses the admin door")
ok(CTX["level"] == 1, "and the level did not move")
st, body = app.handle_post({"action": "add", "name": "Run", "when_kind": "time",
                            "when": {"days": ["mon"], "at": "06:45"}, "then_text": "Time for a run?",
                            "cooldown_min": 60}, now=CREATED)
ok(st == 200 and body["triggers"][0]["status"] == "active" and body["triggers"][0]["author"] == "jordan"
   and body["triggers"][0]["cooldown_s"] == 3600 and body["triggers"][0]["added_by_rivia"] is False,
   "add: Jordan's trigger is his and on at once")
tid = body["triggers"][0]["id"]
st, body = app.handle_post({"action": "update", "id": tid, "name": "Run!", "cooldown_s": 1200}, now=CREATED)
ok(st == 200 and body["triggers"][0]["name"] == "Run!" and body["triggers"][0]["cooldown_s"] == 1200, "update")
ok(app.handle_post({"action": "update", "id": tid, "cooldown_s": 60})[0] == 400, "update: cooldown under 10 min refused")
ok(app.handle_post({"action": "update", "id": tid, "cooldown_s": 600, "cooldown_min": 10})[0] == 400,
   "send cooldown_s or cooldown_min, not both")
ok(app.handle_post({"action": "update", "id": tid, "status": "active"})[0] == 400, "update can't set status directly")
ok(app.handle_post({"action": "off", "id": tid}, now=CREATED)[1]["triggers"][0]["status"] == "off", "off")
ok(app.handle_post({"action": "off", "id": tid})[0] == 409, "off twice: 409")
ok(app.handle_post({"action": "on", "id": tid}, now=CREATED)[1]["triggers"][0]["status"] == "active", "on")
ok(app.handle_post({"action": "approve", "id": tid})[0] == 409, "approve a trigger that isn't waiting: 409")
ok(app.handle_post({"action": "on", "id": 9999})[0] == 404, "unknown id: 404")
ok(app.handle_post({"action": "delete", "id": 9999})[0] == 404, "delete unknown: 404")
for bad_body in ({}, {"action": "fly"}, [], "x", {"action": "off", "id": tid, "extra": 1}, {"action": "off", "id": "1"},
                 {"action": "add"}, {"action": "level"}, {"action": "level", "level": 4}):
    ok(app.handle_post(bad_body)[0] == 400, "bad body %r: 400" % (bad_body,))
reset(level=2)
trg.tool_suggest(**args)
sid = trg.list_triggers()[0]["id"]
st, body = app.handle_post({"action": "approve", "id": sid}, now=CREATED)
ok(st == 200 and body["triggers"][0]["status"] == "active", "approve a suggestion")
trg.tool_suggest(**dict(args, name="Second"))
sid2 = [t for t in trg.list_triggers() if t["status"] == "suggested"][0]["id"]
st, body = app.handle_post({"action": "decline", "id": sid2})
ok(st == 200 and all(t["id"] != sid2 for t in body["triggers"]), "decline: it leaves the list")
ok(app.handle_post({"action": "on", "id": sid2})[0] == 409, "a declined trigger can't be switched on")
st, body = app.handle_post({"action": "delete", "id": sid})
ok(st == 200 and body["triggers"] == [], "delete")
CTX["update_calls"].clear()
st, body = app.handle_post({"action": "level", "level": 3})
ok(st == 200 and body["level"] == 3 and CTX["update_calls"] == [({"trigger_level": 3}, "app_button")],
   "level: Jordan moves it from the app")
ok(app.handle_get()[1]["level"] == 3, "GET shows the new level")
sys.modules["rivia_context"] = None
try:
    ok(app.handle_post({"action": "level", "level": 2})[0] == 503, "level without the context settings: 503")
finally:
    sys.modules["rivia_context"] = fake_ctx
reset(level=3)
trg.tool_add(**args, author="rivia")
ok(app.handle_get()[1]["triggers"][0]["added_by_rivia"] is True, "the list marks triggers added by Rivia")
st, body = app.handle_post({"action": "off", "id": trg.list_triggers()[0]["id"]}, now=CREATED)
ok(st == 200 and body["triggers"][0]["status"] == "off", "he can switch an 'added by Rivia' trigger off")

# =============================================================================
print("10. Approvals feed items")
# =============================================================================
reset(level=2)
ok(trg.approval_items() == [] and trg.pending_suggestions(count_only=True) == 0, "nothing waiting: empty")
trg.tool_suggest(**args)
trg.tool_add(**dict(args, name="Jordan asked"), author="jordan")
items = trg.approval_items()
ok(len(items) == 2 and all(i["kind"] == "trigger_suggestion" for i in items), "two waiting items of kind trigger_suggestion")
ok(all(set(i) == {"kind", "id", "title", "why", "created", "author", "approve_effect"} for i in items)
   and all(len(i["why"]) <= 200 and len(i["title"]) <= 120 for i in items), "item shape and lengths like blueprints")
ok({i["author"] for i in items} == {"rivia", "jordan"}, "each says who it came from")
ok(any("Rivia suggests" in i["why"] for i in items) and any("You asked Rivia" in i["why"] for i in items), "plain 'why' text")

# =============================================================================
print("11. Rivia's three tools in rivia_registry")
# =============================================================================
by_name = {e.name: e for e in registry.REGISTRY}
for name, kind in (("my_triggers", "reads"), ("suggest_trigger", "acts"), ("add_trigger", "acts")):
    e = by_name.get(name)
    ok(e is not None and e.kind == kind and e.label == "Self" and e.switch == "triggers" and 1 <= e.time_budget_s <= 25
       and e.gate is not None and "phone" not in name and not name.startswith("app_"),
       "%s: %s, Self, switch 'triggers', budget 1-25, gated by ctx" % (name, kind))
    descriptions = e.description + "\n" + inspect.getdoc(e.fn)
    ok(not any(word in descriptions.lower() for word in ("confirm", "decline", "in approvals")),
       "%s describes the current approval flow" % name)
ok(not any(registry._is_forbidden_name(n) for n in ("my_triggers", "suggest_trigger", "add_trigger")),
   "names pass the forbidden-name check")
ok(by_name["add_trigger"].fn is registry.add_trigger and callable(registry.add_trigger_summary), "add_trigger has a summary function")
summary = registry.add_trigger_summary("Run", "time", {"days": ["mon"], "at": "06:45"}, "Time for a run?", "rivia")
ok("added by Rivia" in summary and "06:45" in summary and "Time for a run?" in summary, "summary text: %s" % summary)
ok(registry.add_trigger_summary("x", "bogus", {}, "y").startswith("Add a trigger"), "summary never raises on a bad trigger")
reset(level=3)
ok(all(n in registry.listed_names() for n in ("my_triggers", "suggest_trigger", "add_trigger")),
   "listed on her door while ctx and triggers are on")
SWITCHES["ctx"] = False
ok(not any(n in registry.listed_names() for n in ("my_triggers", "suggest_trigger", "add_trigger")),
   "not listed while ctx is off")
SWITCHES.update(ctx=True, triggers=False)
ok(not any(n in registry.listed_names() for n in ("my_triggers", "suggest_trigger", "add_trigger")),
   "not listed while triggers is off")
SWITCHES["triggers"] = True
REG_ARGS = {k: v for k, v in args.items() if k != "now"}
ok(registry.call_tool_guarded("my_triggers") == [], "my_triggers through the guarded path: empty list")
res = registry.call_tool_guarded("add_trigger", dict(REG_ARGS, author="rivia"))
ok(res.get("ok") and res.get("status") == "active", "add_trigger through the guarded path at level 3: %s" % res)
res = registry.call_tool_guarded("suggest_trigger", dict(REG_ARGS, name="Another"))
ok(res.get("ok") and res.get("status") == "suggested", "suggest_trigger through the guarded path: %s" % res)
listing = registry.call_tool_guarded("my_triggers")
ok(len(listing) == 2 and {t["status"] for t in listing} == {"active", "suggested"}, "my_triggers shows both")
allowed_keys = {"id", "name", "when_kind", "when", "summary", "then_kind", "then_text", "author", "added_by_rivia",
                "status", "cooldown_s", "last_fired", "fired_today", "created_at"}
ok(all(set(t) == allowed_keys for t in listing), "my_triggers shows labels only: %s" % sorted(listing[0]))
taint.mark("routine_note")
res = registry.call_tool_guarded("add_trigger", dict(REG_ARGS, name="After outside text", author="rivia"))
ok(res.get("code") == "after_untrusted", "after outside text, add_trigger is refused like every acting tool")
res = registry.call_tool_guarded("suggest_trigger", dict(REG_ARGS, name="After outside text"))
ok(res.get("code") == "after_untrusted", "and so is suggest_trigger")
ok(registry.call_tool_guarded("my_triggers") is not None, "reading is still fine")
taint.clear()
CTX["update_calls"].clear()
registry.call_tool_guarded("add_trigger", dict(REG_ARGS, name="Level try", author="rivia", level=3))
ok(CTX["update_calls"] == [], "a stray 'level' argument changes nothing (bad_args or ignored)")

# =============================================================================
print("12. Safety: S1 no raw signals, S2 store location and no copies, mood untouched")
# =============================================================================
reset()
SNAP.update(headphones=True, since={"headphones": CREATED + 60}, lat=40.7128, lon=-74.0060, ssid="HomeNet",
            bssid="aa:bb:cc:dd:ee:ff", speed=31.2)
make_change("headphones", True, for_min=0)
fired = trg.evaluate(dict(SNAP), None, T0)
blob = repr(fired) + repr(QUEUE) + repr(trg.tool_my_triggers()) + repr(trg.screen())
ok(len(fired) == 1 and not any(s in blob for s in ("40.71", "74.00", "HomeNet", "aa:bb", "31.2")),
   "raw coordinates, speed and Wi-Fi in a snapshot never reach what Rivia sees or the queue")
ok(trg.db_path() == os.path.join(TMP, "context", "triggers.db"), "triggers.db is ~/rivia/context/triggers.db: %s" % trg.db_path())
ok(os.path.exists(trg.db_path()) and (os.stat(trg.db_path()).st_mode & 0o777) == 0o600, "owner-only file")
src = open(trg.__file__, encoding="utf-8").read()
ok(not any(w in src for w in ("shutil", "copyfile", "copy2", "rivia_gcal", "backup(", "upload", "rivia_emotion",
                              "rivia_appraisal", "rivia_skills", "rivia_memory", "edit_mood", "set_mood")),
   "rivia_triggers.py copies nothing and imports no mood, skills or memory code")
imports = sorted(set(re.findall(r"^\s*import (rivia_\w+)", src, re.M)))
ok(set(imports) <= {"rivia_store", "rivia_time", "rivia_routines", "rivia_toggles", "rivia_context", "rivia_speak"},
   "rivia_triggers only imports store, time, routines, toggles, context and speak: %s" % imports)
app_src = open(app.__file__, encoding="utf-8").read()
ok("rivia_emotion" not in app_src and "mood" not in app_src.lower(), "the phone door has no mood code")
reg_src = open(registry.__file__, encoding="utf-8").read()
ok("trigger_level" not in reg_src and "set_level" not in reg_src and "update_settings" not in reg_src,
   "rivia_registry never names the ladder setter")
ok(not hasattr(registry, "set_level") and not hasattr(registry, "set_trigger_level"), "no ladder-changing tool exists")
ok(trg.DOOR == "app_button" and app.DOOR == "app_button", "the ladder moves only through door app_button")

for _label in FAIL_LABELS:
    print("FAILED:", _label)
print("\n%d checks, %d failed" % (CHECKS, FAILED))
sys.exit(1 if FAILED else 0)
