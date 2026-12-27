"""Builder K2 (skill track): per-connector rules.db (log, text+meaning search), one plain-code
hard-rule checker enforced at every tool call, check_my_plan/search_rules/suggest_rule,
Jordan's connector_rules routes, and Hub rules counts.

Throwaway RIVIA_DIR, fake clock, fake embed runner; never touches ~/rivia, ~/.rivia or live code.
    python test_rules.py
"""
import asyncio
import http.client as http_client
import json
import os
import secrets
import socket
import sqlite3
import sys
import tempfile
import threading
import time
import urllib.parse
from datetime import datetime
from zoneinfo import ZoneInfo

import _paths  # tests/_paths.py: the one place tests learn where the code is
_paths.add_code_to_path()

TMP = tempfile.mkdtemp()
DOT = os.path.join(TMP, "dot")
os.makedirs(DOT, mode=0o700)
RIVIA_DIR = os.path.join(TMP, "rivia")
os.makedirs(os.path.join(RIVIA_DIR, "logs"), exist_ok=True)
os.makedirs(os.path.join(RIVIA_DIR, "state"), exist_ok=True)

os.environ.update(
    RIVIA_DIR=RIVIA_DIR,
    RIVIA_HOME=RIVIA_DIR,
    RIVIA_DOTDIR=DOT,
    RIVIA_DB=os.path.join(TMP, "auth.db"),
    RIVIA_ADMIN_TOKEN_PATH=os.path.join(DOT, "admin.token"),
    HOME=TMP,
    RIVIA_ISSUER="https://mcp.rivia.observer",
    RIVIA_JWT_KEY=secrets.token_hex(32),
    RIVIA_SIGNIN_CHECK="0",
    RIVIA_BODY_COLLECTOR="0",
    RIVIA_DREAM="0",
    RIVIA_GOOGLE_TOKEN_PATH=os.path.join(DOT, "google_token.json"),
    RIVIA_EMBED_MODEL=os.path.join(TMP, "no-model.gguf"),
    RIVIA_CONNECTORS_DIR=str(_paths.FIXTURES / "connectors"),
)

import uvicorn  # noqa: E402
from fastmcp import Client, FastMCP  # noqa: E402
from fastmcp.tools import tool as _fm_tool  # noqa: E402

import rivia_connectors as connectors  # noqa: E402
import rivia_connectors_app as connectors_app  # noqa: E402
import rivia_connector_settings as connector_settings  # noqa: E402
import rivia_auth as ra  # noqa: E402
import rivia_embed as embed  # noqa: E402
import rivia_normal as normal  # noqa: E402
import rivia_registry as reg  # noqa: E402
import rivia_rules as rules  # noqa: E402
import rivia_server as rs  # noqa: E402
import rivia_skills as trust_skills  # noqa: E402
import rivia_taint as taint  # noqa: E402
import rivia_toggles as toggles  # noqa: E402
import rivia_trust as _trust  # noqa: E402
# T155 round 2: an acting connector tool not on trust.REVIEWED_ACTING_TOOLS is always asked first. This suite's fixture
# acting tool plays a reviewed tool so it can still test mode 2 (the hard-limit suite tests the unreviewed case).
_trust.REVIEWED_ACTING_TOOLS = dict(_trust.REVIEWED_ACTING_TOOLS, hello=frozenset({"hello_mark"}))
_orig_installed = connectors.is_installed_connector
connectors.is_installed_connector = lambda n: n == "hello" or _orig_installed(n)   # the fixture plays the installed reviewed connector
import rivia_tools as tools  # noqa: E402

TZ = ZoneInfo("America/New_York")
FAILED = 0
CHECKS = 0


def ok(cond, label):
    global FAILED, CHECKS
    CHECKS += 1
    if cond:
        print("  ok ·", label)
    else:
        print("FAIL ·", label)
        FAILED += 1


def ny_ts(y, mo, d, h=12, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=TZ).timestamp()


def http(base, path, token=None, body=None, method=None, raw=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    verb = method or ("POST" if data is not None else "GET")
    u = urllib.parse.urlsplit(base)
    headers = {}
    if token:
        headers["authorization"] = "Bearer " + token
    if data is not None:
        headers["content-type"] = "application/json"
        headers["content-length"] = str(len(data))
    conn = http_client.HTTPConnection(u.hostname, u.port, timeout=10)
    try:
        conn.putrequest(verb, path)
        for k, v in headers.items():
            conn.putheader(k, v)
        conn.endheaders()
        if data is not None:
            try:
                conn.send(data)
            except (BrokenPipeError, ConnectionResetError):
                pass
        resp = conn.getresponse()
        text, status = resp.read().decode(), resp.status
    finally:
        conn.close()
    try:
        return status, json.loads(text)
    except ValueError:
        return status, text


def fake_embed_runner(texts):
    """Deterministic unit-length vectors along 4 semantic axes (no shared keywords needed)."""
    out = []
    for t in texts:
        low = t.lower()
        v = [0.0] * embed.DIM
        if any(w in low for w in ("sleep", "bedtime", "night", "rest", "quiet")):
            v[0] = 1.0
        if any(w in low for w in ("dentist", "doctor", "medical", "clinic", "health")):
            v[1] = 1.0
        if any(w in low for w in ("brief", "short", "concise", "terse", "summarize")):
            v[2] = 1.0
        if any(w in low for w in ("workout", "gym", "exercise", "morning")):
            v[3] = 1.0
        if not any(v[:4]):
            v[4] = 1.0
        norm = sum(x * x for x in v) ** 0.5
        out.append([x / norm for x in v])
    return out


# Install fake clock across rules and taint
FAKE_NOW = [ny_ts(2026, 12, 14, 14, 0)]
rules.NOW = lambda: FAKE_NOW[0]
rules.EMBED_RUNNER = lambda texts: None
taint.NOW = lambda: FAKE_NOW[0]
taint.clear()

# Load fixture connectors (includes 'hello' with hello_greet [reads], hello_mark [acts], hello_peek [reads], hello_cloud [reads])
connectors.load_all()

# =============================================================================
print("1. Storage: missing rules.db creates no file; add/edit/disable/enable/delete log 1 row each atomically")
# =============================================================================
hello_db = rules.db_path("hello")
rivia_db = rules.db_path("rivia")
ok(not os.path.exists(hello_db) and not os.path.exists(rivia_db),
   "no rules.db exists before first write")

# Every read on missing rules.db returns empty and creates no file
ok(rules.list_rules("hello") == [] and rules.list_suggestions("hello") == []
   and rules.list_log("hello") == [] and rules.search_rules("hello") == [],
   "reads on missing rules.db return empty lists")
ev_empty = rules.evaluate([{"tool": "hello_greet", "args": {}}])
ok(ev_empty["allowed"] is True and ev_empty["blocked"] == [] and ev_empty["reminders"] == [],
   "evaluate on missing rules.db returns allowed=True, blocked=[], reminders=[]")
ok(rules.hub_status()["hello"] == {"hard": 0, "soft": 0, "pending": 0},
   "hub_status reports zeros for missing rules.db")
ok(rules.screen_view("hello") == {"ok": True, "connector": "hello", "builtin": False, "rules": [], "suggestions": [], "log": []},
   "screen_view reports empty lists for missing rules.db")
ok(not os.path.exists(hello_db) and not os.path.exists(rivia_db)
   and not os.path.exists(os.path.dirname(hello_db)),
   "none of the read paths created rules.db or its folder")

# Failed edit/delete on missing DB returns 404 without creating file
for bad_act in ("edit", "disable", "enable", "delete"):
    caught = None
    try:
        rules.write_rule("hello", bad_act, rule_id=1, text="x" if bad_act == "edit" else None)
    except rules.RuleError as e:
        caught = e
    ok(caught is not None and caught.status == 404, "%s on missing rules.db raises 404" % bad_act)
ok(not os.path.exists(hello_db), "failed mutations on missing rules.db create no file")

# Non-app_button door is refused
door_refused = False
try:
    rules.add_rule("hello", "soft", "Keep greetings friendly", by="rivia")
except rules.RuleError as e:
    door_refused = (e.status == 403 and e.code == "not_allowed")
ok(door_refused and not os.path.exists(hello_db), "non-app_button door refused without creating file")

# Add, edit, disable, enable, delete each write exactly one rules_log row
r1 = rules.add_rule("hello", "soft", "Keep greetings short", note="first rule")
ok(os.path.isfile(hello_db) and r1["id"] == 1 and r1["kind"] == "soft" and r1["active"] is True
   and r1["source"] == "jordan" and r1["check"] is None,
   "add_rule creates rules.db on first write and returns normalized rule")
logs = rules.list_log("hello")
ok(len(logs) == 1 and logs[0]["action"] == "add" and logs[0]["rule_id"] == 1
   and logs[0]["before"] is None and logs[0]["after"]["text"] == "Keep greetings short"
   and logs[0]["by"] == "app_button" and logs[0]["note"] == "first rule",
   "add writes exactly 1 rules_log row with before=None and after snapshot")

r1_ed = rules.edit_rule("hello", 1, text="Keep greetings brief and warm", note="refined")
logs = rules.list_log("hello")
ok(len(logs) == 2 and logs[0]["action"] == "edit" and r1_ed["text"] == "Keep greetings brief and warm"
   and logs[0]["before"]["text"] == "Keep greetings short"
   and logs[0]["after"]["text"] == "Keep greetings brief and warm"
   and logs[0]["note"] == "refined",
   "edit writes exactly 1 rules_log row with before and after snapshots")

r1_dis = rules.disable_rule("hello", 1, note="pause")
logs = rules.list_log("hello")
ok(len(logs) == 3 and logs[0]["action"] == "disable" and r1_dis["active"] is False
   and logs[0]["before"]["active"] is True and logs[0]["after"]["active"] is False,
   "disable writes exactly 1 rules_log row")

r1_en = rules.enable_rule("hello", 1, note="resume")
logs = rules.list_log("hello")
ok(len(logs) == 4 and logs[0]["action"] == "enable" and r1_en["active"] is True
   and logs[0]["before"]["active"] is False and logs[0]["after"]["active"] is True,
   "enable writes exactly 1 rules_log row")

rules.delete_rule("hello", 1, note="cleanup")
logs = rules.list_log("hello")
ok(len(logs) == 5 and logs[0]["action"] == "delete" and logs[0]["rule_id"] == 1
   and logs[0]["before"]["text"] == "Keep greetings brief and warm" and logs[0]["after"] is None
   and rules.list_rules("hello") == [],
   "delete removes rule and writes exactly 1 rules_log row with after=None")

# Atomicity check: a trigger failing rules_log insert rolls back the rules insert too
con_atom = sqlite3.connect(hello_db, isolation_level=None)
con_atom.execute(
    "create trigger fail_log_once before insert on rules_log begin "
    "select raise(abort, 'simulated log failure'); end;"
)
con_atom.close()
atom_raised = False
try:
    rules.add_rule("hello", "soft", "Should roll back completely")
except sqlite3.IntegrityError:
    atom_raised = True
con_atom = sqlite3.connect(hello_db, isolation_level=None)
con_atom.execute("drop trigger fail_log_once")
con_atom.close()
ok(atom_raised and rules.list_rules("hello") == [] and len(rules.list_log("hello")) == 5,
   "rules + rules_log write is atomic in one transaction (log failure rolls back rule insert)")

# =============================================================================
print("2. Hard-rule vocabulary validation (all 6 types valid & invalid cases)")
# =============================================================================
valid_checks = [
    ("hello", {"type": "forbid_tool", "tool": "hello_greet"}),
    ("hello", {"type": "quiet_hours", "start": "22:00", "end": "07:00", "tools": ["hello_mark"]}),
    ("hello", {"type": "quiet_hours", "start": "09:00", "end": "17:00", "tools": []}),
    ("hello", {"type": "max_per_day", "tool": "hello_greet", "n": 5}),
    ("hello", {"type": "needs_confirm", "tool": "hello_mark"}),
    ("hello", {"type": "forbid_arg", "tool": "hello_mark", "arg": "note", "equals": ["secret", "private"]}),
    ("hello", {"type": "forbid_arg", "tool": "hello_mark", "arg": "note", "contains": ["password"]}),
    ("hello", {"type": "only_when_asked", "tool": "hello_mark"}),
    ("rivia", {"type": "forbid_tool", "tool": "check_myself"}),
    ("rivia", {"type": "only_when_asked", "tool": "suggest_rule"}),
]
for plug, chk in valid_checks:
    norm = rules.validate_check(plug, chk)
    ok(norm["type"] == chk["type"], "valid check accepted (%s: %s)" % (plug, chk["type"]))

invalid_checks = [
    ("hello", "{not valid json", "bad JSON string"),
    ("hello", ["not", "a", "dict"], "non-dict check"),
    ("hello", {"type": "magic_ai_check", "tool": "hello_greet"}, "unknown type"),
    ("hello", {"type": "forbid_tool", "tool": "hello_greet", "extra": 1}, "extra key on forbid_tool"),
    ("hello", {"type": "quiet_hours", "start": "25:00", "end": "07:00", "tools": []}, "bad hour 25:00"),
    ("hello", {"type": "quiet_hours", "start": "22:60", "end": "07:00", "tools": []}, "bad minute 22:60"),
    ("hello", {"type": "quiet_hours", "start": "9:00", "end": "17:00", "tools": []}, "non-HH:MM time"),
    ("hello", {"type": "quiet_hours", "start": "10:00", "end": "10:00", "tools": []}, "start equals end"),
    ("hello", {"type": "max_per_day", "tool": "hello_greet", "n": 0}, "max_per_day n=0"),
    ("hello", {"type": "max_per_day", "tool": "hello_greet", "n": -3}, "max_per_day negative"),
    ("hello", {"type": "max_per_day", "tool": "hello_greet", "n": 1001}, "max_per_day n=1001"),
    ("hello", {"type": "max_per_day", "tool": "hello_greet", "n": True}, "max_per_day n=True bool"),
    ("hello", {"type": "needs_confirm", "tool": "hello_greet"}, "needs_confirm on reads tool"),
    ("rivia", {"type": "needs_confirm", "tool": "suggest_rule"}, "needs_confirm on rivia built-in"),
    ("hello", {"type": "forbid_arg", "tool": "hello_mark", "arg": "note", "equals": ["a"], "contains": ["b"]}, "forbid_arg both equals and contains"),
    ("hello", {"type": "forbid_arg", "tool": "hello_mark", "arg": "note"}, "forbid_arg neither equals nor contains"),
    ("hello", {"type": "forbid_arg", "tool": "hello_mark", "arg": "note", "contains": [""]}, "forbid_arg empty string in contains"),
    ("hello", {"type": "forbid_arg", "tool": "hello_mark", "arg": "", "equals": ["x"]}, "forbid_arg empty arg"),
    ("hello", {"type": "forbid_tool", "tool": "check_myself"}, "rule naming another connector's tool (rivia in hello)"),
    ("rivia", {"type": "forbid_tool", "tool": "hello_greet"}, "rule naming another connector's tool (hello in rivia)"),
    ("rivia", {"type": "forbid_tool", "tool": "check_my_plan"}, "forbid check_my_plan refused"),
    ("rivia", {"type": "forbid_tool", "tool": "search_rules"}, "forbid search_rules refused"),
    ("rivia", {"type": "quiet_hours", "start": "22:00", "end": "07:00", "tools": ["check_my_plan"]}, "quiet_hours on check_my_plan refused"),
    ("rivia", {"type": "max_per_day", "tool": "search_rules", "n": 1}, "max_per_day on search_rules refused"),
    ("rivia", {"type": "only_when_asked", "tool": "check_my_plan"}, "only_when_asked on check_my_plan refused"),
]
for plug, bad_chk, label in invalid_checks:
    refused = False
    try:
        rules.validate_check(plug, bad_chk)
    except rules.RuleError:
        refused = True
    ok(refused, "invalid check refused: %s" % label)

# Soft/hard text/check invariants
for kind, text, chk, label in (
    ("hard", "Missing check", None, "hard without check"),
    ("soft", "Soft with check", {"type": "forbid_tool", "tool": "hello_greet"}, "soft with check"),
    ("soft", "   ", None, "empty text"),
    ("soft", "x" * 301, None, "text > 300 chars"),
    ("medium", "Bad kind", None, "invalid kind"),
):
    refused = False
    try:
        rules.add_rule("hello", kind, text, chk)
    except rules.RuleError:
        refused = True
    ok(refused, "invalid rule rejected: %s" % label)

# =============================================================================
print("3. evaluate(): all 6 hard rule types, soft reminders, unknown tool")
# =============================================================================
# 3a. unknown tool -> blocked with why "unknown tool"
ev_unk = rules.evaluate([{"tool": "totally_made_up_tool", "args": {}}])
ok(ev_unk["allowed"] is False and len(ev_unk["blocked"]) == 1
   and ev_unk["blocked"][0]["why"] == "unknown tool" and ev_unk["blocked"][0]["step"] == 0,
   "unknown tool is blocked with why='unknown tool': %s" % ev_unk)

# 3b. forbid_tool (active blocks; disabled allows)
r_forbid = rules.add_rule("hello", "hard", "Never peek at marks", {"type": "forbid_tool", "tool": "hello_peek"})
ev_fb = rules.evaluate([{"tool": "hello_peek", "args": {}}])
ok(ev_fb["allowed"] is False and ev_fb["blocked"][0]["rule_id"] == r_forbid["id"]
   and ev_fb["blocked"][0]["rule"] == "Never peek at marks",
   "forbid_tool blocks matching tool")
ok(rules.evaluate([{"tool": "hello_greet", "args": {}}])["allowed"] is True,
   "forbid_tool does not block other tools")
rules.disable_rule("hello", r_forbid["id"])
ok(rules.evaluate([{"tool": "hello_peek", "args": {}}])["allowed"] is True,
   "disabled hard rule does not block")
rules.delete_rule("hello", r_forbid["id"])

# 3c. quiet_hours: same-day & wrapping midnight, empty tools list vs specific tool, step 'when'
r_qh_day = rules.add_rule(
    "hello", "hard", "No cloud calls during lunch",
    {"type": "quiet_hours", "start": "12:00", "end": "13:00", "tools": ["hello_cloud"]},
)
ok(rules.evaluate([{"tool": "hello_cloud", "args": {}}], now=ny_ts(2026, 12, 14, 11, 59))["allowed"] is True,
   "quiet_hours same-day: 11:59 outside -> allowed")
ok(rules.evaluate([{"tool": "hello_cloud", "args": {}}], now=ny_ts(2026, 12, 14, 12, 30))["allowed"] is False,
   "quiet_hours same-day: 12:30 inside -> blocked")
ok(rules.evaluate([{"tool": "hello_cloud", "args": {}}], now=ny_ts(2026, 12, 14, 13, 0))["allowed"] is True,
   "quiet_hours same-day: 13:00 boundary outside -> allowed")
ok(rules.evaluate([{"tool": "hello_greet", "args": {}}], now=ny_ts(2026, 12, 14, 12, 30))["allowed"] is True,
   "quiet_hours specific tool list does not block unlisted tool")
ok(rules.evaluate([{"tool": "hello_cloud", "args": {}, "when": "2026-12-14T12:15"}], now=ny_ts(2026, 12, 14, 9, 0))["allowed"] is False,
   "quiet_hours honors step 'when' ISO local time")
rules.delete_rule("hello", r_qh_day["id"])

r_qh_wrap = rules.add_rule(
    "hello", "hard", "Quiet night for all hello tools",
    {"type": "quiet_hours", "start": "22:00", "end": "07:00", "tools": []},
)
ok(rules.evaluate([{"tool": "hello_greet", "args": {}}], now=ny_ts(2026, 12, 14, 21, 59))["allowed"] is True,
   "quiet_hours midnight wrap: 21:59 outside -> allowed")
ok(rules.evaluate([{"tool": "hello_greet", "args": {}}], now=ny_ts(2026, 12, 14, 22, 0))["allowed"] is False,
   "quiet_hours midnight wrap: 22:00 inside -> blocked")
ok(rules.evaluate([{"tool": "hello_mark", "args": {"note": "x"}}], now=ny_ts(2026, 12, 15, 2, 30))["allowed"] is False,
   "quiet_hours midnight wrap: 02:30 inside (empty tools = all connector tools) -> blocked")
ok(rules.evaluate([{"tool": "hello_greet", "args": {}}], now=ny_ts(2026, 12, 15, 6, 59))["allowed"] is False,
   "quiet_hours midnight wrap: 06:59 inside -> blocked")
ok(rules.evaluate([{"tool": "hello_greet", "args": {}}], now=ny_ts(2026, 12, 15, 7, 0))["allowed"] is True,
   "quiet_hours midnight wrap: 07:00 outside -> allowed")
rules.delete_rule("hello", r_qh_wrap["id"])

# 3d. max_per_day: n allowed, n+1 blocked, resets next NY day, count=False does not count
r_max = rules.add_rule("hello", "hard", "At most 2 greetings per day", {"type": "max_per_day", "tool": "hello_greet", "n": 2})
day1 = ny_ts(2026, 12, 14, 10, 0)
day2 = ny_ts(2026, 12, 15, 10, 0)
# Dry-run (count=False) does not consume quota
ok(rules.evaluate([{"tool": "hello_greet", "args": {}}], now=day1, count=False)["allowed"] is True
   and rules.evaluate([{"tool": "hello_greet", "args": {}}], now=day1, count=False)["allowed"] is True
   and rules.evaluate([{"tool": "hello_greet", "args": {}}], now=day1, count=False)["allowed"] is True,
   "max_per_day with count=False does not increment counts")
# Counted calls: 1 and 2 succeed, 3 is blocked, next day succeeds again
ok(rules.evaluate([{"tool": "hello_greet", "args": {}}], now=day1, count=True)["allowed"] is True,
   "max_per_day call 1/2 allowed")
ok(rules.evaluate([{"tool": "hello_greet", "args": {}}], now=day1, count=True)["allowed"] is True,
   "max_per_day call 2/2 allowed")
ev_over = rules.evaluate([{"tool": "hello_greet", "args": {}}], now=day1, count=True)
ok(ev_over["allowed"] is False and ev_over["blocked"][0]["rule_id"] == r_max["id"],
   "max_per_day call 3/2 blocked")
ok(rules.evaluate([{"tool": "hello_greet", "args": {}}], now=day2, count=True)["allowed"] is True,
   "max_per_day resets on next New York day")
rules.delete_rule("hello", r_max["id"])

# 3e. forbid_arg: equals and contains (case-insensitive)
r_arg_eq = rules.add_rule(
    "hello", "hard", "Never mark VIP",
    {"type": "forbid_arg", "tool": "hello_mark", "arg": "note", "equals": ["VIP"]},
)
r_arg_ct = rules.add_rule(
    "hello", "hard", "Never include password in mark",
    {"type": "forbid_arg", "tool": "hello_mark", "arg": "note", "contains": ["Password"]},
)
ok(rules.evaluate([{"tool": "hello_mark", "args": {"note": "vip"}}])["allowed"] is False,
   "forbid_arg equals matches case-insensitively")
ok(rules.evaluate([{"tool": "hello_mark", "args": {"note": "my PASSWORD here"}}])["allowed"] is False,
   "forbid_arg contains matches case-insensitively")
ok(rules.evaluate([{"tool": "hello_mark", "args": {"note": "normal note"}}])["allowed"] is True,
   "forbid_arg allows non-matching arg")
rules.delete_rule("hello", r_arg_eq["id"])
rules.delete_rule("hello", r_arg_ct["id"])

# 3f. only_when_asked: chat ok, origin="routine" blocked
r_asked = rules.add_rule(
    "hello", "hard", "Only mark when Jordan asks",
    {"type": "only_when_asked", "tool": "hello_mark"},
)
ok(rules.evaluate([{"tool": "hello_mark", "args": {"note": "hi"}}], origin="chat")["allowed"] is True,
   "only_when_asked allows origin='chat'")
ok(rules.evaluate([{"tool": "hello_mark", "args": {"note": "hi"}}], origin="routine")["allowed"] is False,
   "only_when_asked blocks origin='routine'")
rules.delete_rule("hello", r_asked["id"])

# 3g. soft rules never block and come back as reminders (active only, max 5)
soft_ids = []
for i in range(6):
    sr = rules.add_rule("hello", "soft", "Soft reminder number %d about greetings" % i)
    soft_ids.append(sr["id"])
rules.disable_rule("hello", soft_ids[5])
ev_soft = rules.evaluate([{"tool": "hello_greet", "args": {}}])
ok(ev_soft["allowed"] is True and ev_soft["blocked"] == []
   and len(ev_soft["reminders"]) == 5
   and all(r["rule_id"] != soft_ids[5] for r in ev_soft["reminders"]),
   "soft rules never block, disabled soft excluded, and up to 5 active soft rules return as reminders")
for sid in soft_ids:
    rules.delete_rule("hello", sid)

# =============================================================================
print("4. Search: meaning order with fake runner + FTS fallback when embed returns None")
# =============================================================================
rules.EMBED_RUNNER = fake_embed_runner
s_sleep = rules.add_rule("hello", "soft", "Respect quiet bedtime hours for rest")
s_dent = rules.add_rule("hello", "soft", "Double check clinic and medical times")
s_brief = rules.add_rule("hello", "soft", "Keep responses short and concise")
s_off = rules.add_rule("hello", "soft", "Disabled dentist rule should never appear")
rules.disable_rule("hello", s_off["id"])

# Verify rule_vectors populated in rules.db
con_v = sqlite3.connect(hello_db)
vec_count = con_v.execute("select count(*) from rule_vectors where model = ?", (embed.MODEL_NAME,)).fetchone()[0]
con_v.close()
ok(vec_count >= 3, "rule_vectors populated with bge-small model name (%d rows)" % vec_count)

# Meaning search: query "dentist" shares NO word with "Double check clinic and medical times"
hits_meaning = rules.search_rules("dentist appointment", connector="hello")
ok(len(hits_meaning) == 1 and hits_meaning[0]["id"] == s_dent["id"]
   and hits_meaning[0]["connector"] == "hello" and hits_meaning[0]["builtin"] is False
   and hits_meaning[0]["kind"] == "soft",
   "meaning search finds semantically matching rule with zero shared words (disabled excluded): %s" % hits_meaning)

# Meaning order: weighted fake runner giving explicit scores 0.9 vs 0.6
def ordered_runner(texts):
    out = []
    for t in texts:
        low = t.lower()
        v = [0.0] * embed.DIM
        if "query_topic" in low:
            v[0] = 1.0
        elif "short" in low:
            v[0], v[1] = 0.9, (1.0 - 0.9 ** 2) ** 0.5
        elif "bedtime" in low:
            v[0], v[1] = 0.6, (1.0 - 0.6 ** 2) ** 0.5
        else:
            v[2] = 1.0
        out.append(v)
    return out

# Clear cached vectors so ordered_runner indexes fresh
con_v = sqlite3.connect(hello_db, isolation_level=None)
con_v.execute("delete from rule_vectors")
con_v.close()
rules.EMBED_RUNNER = ordered_runner
hits_ord = rules.search_rules("query_topic", connector="hello")
ok([h["id"] for h in hits_ord] == [s_brief["id"], s_sleep["id"]],
   "meaning search returns higher similarity first (0.9 before 0.6, unrelated excluded): %s" % hits_ord)

# FTS fallback when embed returns None
rules.EMBED_RUNNER = lambda texts: None
hits_fts = rules.search_rules("bedtime", connector="hello")
ok(len(hits_fts) == 1 and hits_fts[0]["id"] == s_sleep["id"],
   "FTS fallback finds keyword match when embed returns None: %s" % hits_fts)
hits_fts_no_word = rules.search_rules("dentist", connector="hello")
ok(hits_fts_no_word == [], "with embed returning None, semantic-only match without keyword is skipped")

for r_tmp in (s_sleep, s_dent, s_brief, s_off):
    rules.delete_rule("hello", r_tmp["id"])

# =============================================================================
print("5. Enforcement at call time: connector acting tool, needs_confirm, built-in, row tool, error fail-closed/open, never-blocked")
# =============================================================================
# Turn connector.hello ON and unlock hello_mark
toggles.set_switch("connector.hello", True, door="app_button", note="rules test")
connector_settings.set_unlocked("hello", "hello_mark", True, door="app_button", note="rules test")

# Give hello_mark mode 2 in trust skill tree (so without needs_confirm it runs directly without Confirm)
scon = normal.db_open()
trust_skills.prepare(scon)
scon.execute(
    "insert or replace into skill_modes(skill, mode, set_at, door, note) values (?, 2, ?, 'app_button', 'test')",
    ("tool:hello_mark", FAKE_NOW[0]),
)
scon.commit()
scon.close()

# Register a core.db row reads probe and row acts probe to test _wrap_row_tool enforcement
row_reads_ran = []
row_acts_ran = []

def _row_reads_fn(word: str = "ok") -> dict:
    row_reads_ran.append(word)
    return tools.ok_reply(kind="probe", data={"word": word})

def _row_acts_fn(word: str = "go") -> dict:
    row_acts_ran.append(word)
    return tools.ok_reply(kind="probe", data={"word": word})

tools.reset_install()
tools.register(
    {
        "test.rules_row_reads": {
            "fn": _fm_tool(_row_reads_fn), "lockable": (), "py_params": {"word": "word"},
            "doors": ("app",), "kind": "reads", "switch": None, "time_budget_s": 5,
            "time_bearing": False, "description": "Test row reads tool.",
        },
        "test.rules_row_acts": {
            "fn": _fm_tool(_row_acts_fn), "lockable": (), "py_params": {"word": "word"},
            "doors": ("app",), "kind": "acts", "switch": None, "time_budget_s": 5,
            "time_bearing": False, "description": "Test row acts tool.",
        },
    },
    (
        {"name": "test_rules_row_reads", "door": "app", "action": "test.rules_row_reads", "preset": {},
         "description": "Test row reads.", "model": 1, "enabled": 1},
        {"name": "test_rules_row_acts", "door": "app", "action": "test.rules_row_acts", "preset": {},
         "description": "Test row acts.", "model": 1, "enabled": 1},
    ),
)

# Start real HTTP server
with socket.socket() as s:
    s.bind(("127.0.0.1", 0))
    PORT = s.getsockname()[1]

server = uvicorn.Server(uvicorn.Config(rs.public_app(), host="127.0.0.1", port=PORT, log_level="warning"))
threading.Thread(target=server.run, daemon=True).start()
for _ in range(200):
    if server.started:
        break
    time.sleep(0.05)
ok(server.started, "real test server started")

BASE = "http://127.0.0.1:%d" % PORT
RIVIA_URL = BASE + "/rivia/v1/mcp"
HUB_URL = BASE + "/hub/v1/mcp"
APP_TOK = ra.mint_door_token("app", 1)["token"]
ADMIN_TOK = ra.mint_door_token("admin", 1)["token"]


async def run_enforcement_and_mcp_tests():
    async with Client(RIVIA_URL, auth=APP_TOK) as c:
        # Tool descriptions check for all 3 built-ins
        tmap = {t.name: t for t in await c.list_tools()}
        for tname in ("check_my_plan", "search_rules", "suggest_rule"):
            ok(tname in tmap, "%s is listed on /rivia/v1/mcp" % tname)
            desc = (tmap[tname].description or "").lower()
            ok("jordan" in desc and "check" in desc and "search" in desc and "suggest" in desc
               and "hard rule" in desc and "always wins" in desc,
               "%s description covers Jordan's ownership, check/search/suggest, and hard rule precedence" % tname)

        # 5a. Connector acting tool blocked by hard rule returns rule_blocked BEFORE Confirm (0 pending created)
        pnd_before = len(connectors.list_pending())
        r_blk = rules.add_rule("hello", "hard", "No marking banned notes",
                               {"type": "forbid_arg", "tool": "hello_mark", "arg": "note", "contains": ["banned"]})
        res_blk = (await c.call_tool("hello_mark", {"note": "this is BANNED"}, raise_on_error=False)).structured_content or {}
        ok(res_blk == {"ok": False, "code": "rule_blocked", "say": "Jordan's rule: No marking banned notes"}
           and len(connectors.list_pending()) == pnd_before,
           "connector acting tool blocked by hard rule returns rule_blocked before Confirm: %s" % res_blk)
        rules.delete_rule("hello", r_blk["id"])

        # 5b. needs_confirm forces Confirm even at mode 2!
        res_m2 = (await c.call_tool("hello_mark", {"note": "mode2-direct"}, raise_on_error=False)).structured_content or {}
        ok(res_m2.get("ok") is True and res_m2.get("status") != "needs_confirm",
           "at mode 2 without needs_confirm rule, hello_mark runs directly: %s" % res_m2)

        r_nc = rules.add_rule("hello", "hard", "Always confirm hello marks",
                              {"type": "needs_confirm", "tool": "hello_mark"})
        res_nc = (await c.call_tool("hello_mark", {"note": "mode2-confirm"}, raise_on_error=False)).structured_content or {}
        ok(res_nc.get("ok") is True and res_nc.get("status") == "needs_confirm" and bool(res_nc.get("confirm_id")),
           "needs_confirm forces Confirm card even at mode 2: %s" % res_nc)
        # Clean up pending card
        connectors.decide_pending(res_nc["confirm_id"], "decline", door="app_button")
        rules.delete_rule("hello", r_nc["id"])

        # 5c. Built-in tool blocked through registry
        r_bi = rules.add_rule("rivia", "hard", "No self-checks right now",
                              {"type": "forbid_tool", "tool": "check_myself"})
        res_bi = (await c.call_tool("check_myself", {}, raise_on_error=False)).structured_content or {}
        ok(res_bi == {"ok": False, "code": "rule_blocked", "say": "Jordan's rule: No self-checks right now"},
           "built-in tool check_myself blocked through registry: %s" % res_bi)
        rules.delete_rule("rivia", r_bi["id"])

        # 5d. Row tool blocked through registry
        r_row = rules.add_rule("rivia", "hard", "No row reads right now",
                               {"type": "forbid_tool", "tool": "test_rules_row_reads"})
        res_row_blk = (await c.call_tool("test_rules_row_reads", {"word": "blocked"}, raise_on_error=False)).structured_content or {}
        ok(res_row_blk == {"ok": False, "code": "rule_blocked", "say": "Jordan's rule: No row reads right now"}
           and "blocked" not in row_reads_ran,
           "row tool blocked through registry without running underlying fn: %s" % res_row_blk)
        rules.delete_rule("rivia", r_row["id"])
        res_row_ok = (await c.call_tool("test_rules_row_reads", {"word": "allowed"}, raise_on_error=False)).structured_content or {}
        ok(res_row_ok.get("ok") is True and "allowed" in row_reads_ran,
           "row tool runs again after hard rule removed")

        # 5e. check_my_plan and search_rules are NEVER blocked (even under rivia wildcard quiet_hours!)
        r_rqh = rules.add_rule("rivia", "hard", "Rivia quiet hours",
                               {"type": "quiet_hours", "start": "00:00", "end": "23:59", "tools": []})
        res_cmp = (await c.call_tool("check_my_plan", {"steps": [{"tool": "check_my_plan", "args": {}}, {"tool": "search_rules", "args": {"query": "x"}}]}, raise_on_error=False)).structured_content or {}
        res_sr = (await c.call_tool("search_rules", {"query": "quiet"}, raise_on_error=False)).structured_content or {}
        res_cm_qh = (await c.call_tool("check_myself", {}, raise_on_error=False)).structured_content or {}
        ok(res_cmp.get("allowed") is True and res_sr.get("ok") is True and res_cm_qh.get("code") == "rule_blocked",
           "check_my_plan and search_rules are never blocked even during rivia wildcard quiet_hours while check_myself is blocked")
        rules.delete_rule("rivia", r_rqh["id"])

        # 5f. Checker exception: fails CLOSED for acts tools, fails OPEN for reads tools; check_my_plan/search_rules unaffected
        orig_eval = rules.evaluate
        rules.evaluate = lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("checker boom"))
        try:
            err_app_act = (await c.call_tool("hello_mark", {"note": "err"}, raise_on_error=False)).structured_content or {}
            err_app_read = (await c.call_tool("hello_greet", {}, raise_on_error=False)).structured_content or {}
            err_row_act = (await c.call_tool("test_rules_row_acts", {"word": "err"}, raise_on_error=False)).structured_content or {}
            err_row_read = (await c.call_tool("test_rules_row_reads", {"word": "err_open"}, raise_on_error=False)).structured_content or {}
            err_bi_act = (await c.call_tool("suggest_rule", {
                "connector": "hello", "kind": "soft", "text": "Test", "why": "Test",
            }, raise_on_error=False)).structured_content or {}
            err_bi_read = (await c.call_tool("my_tools", {}, raise_on_error=False)).structured_content or {}
            err_sr = (await c.call_tool("search_rules", {"query": "anything"}, raise_on_error=False)).structured_content or {}
        finally:
            rules.evaluate = orig_eval

        expected_fail_closed = {"ok": False, "code": "rule_blocked", "say": "rules could not be checked"}
        ok(err_app_act == expected_fail_closed, "checker exception fails CLOSED on connector acts tool: %s" % err_app_act)
        err_app_read.pop("last_card", None)          # (a card of this connector is waiting: a reading tool says so)
        ok(err_app_read == {"ok": True, "greeting": "hi"}, "checker exception fails OPEN on connector reads tool: %s" % err_app_read)
        ok(err_row_act == expected_fail_closed and "err" not in row_acts_ran,
           "checker exception fails CLOSED on row acts tool: %s" % err_row_act)
        ok(err_row_read.get("ok") is True and "err_open" in row_reads_ran,
           "checker exception fails OPEN on row reads tool: %s" % err_row_read)
        ok(err_bi_act == expected_fail_closed, "checker exception fails CLOSED on built-in acts tool: %s" % err_bi_act)
        ok(err_bi_read.get("ok") is True, "checker exception fails OPEN on built-in reads tool")
        ok(err_sr.get("ok") is True, "search_rules is never blocked by checker guard exception")

        # =====================================================================
        print("6. suggest_rule: pending only, validation, cap 10, refused while tainted (after_untrusted)")
        # =====================================================================
        taint.clear()
        rules_before = rules.list_rules("hello")
        sg1 = (await c.call_tool("suggest_rule", {
            "connector": "hello",
            "kind": "hard",
            "text": "Keep greetings under 3 a day",
            "why": "Jordan asked not to be spammed",
            "check": {"type": "max_per_day", "tool": "hello_greet", "n": 3},
        }, raise_on_error=False)).structured_content or {}
        ok(sg1.get("ok") is True and sg1.get("status") == "pending"
           and sg1.get("connector") == "hello" and sg1.get("builtin") is False
           and rules.list_rules("hello") == rules_before
           and len(rules.list_suggestions("hello")) == 1,
           "suggest_rule stores pending suggestion only and activates nothing: %s" % sg1)

        # Invalid suggestion (naming another connector's tool / forbidding check_my_plan) refused
        sg_bad = (await c.call_tool("suggest_rule", {
            "connector": "hello",
            "kind": "hard",
            "text": "Block check_myself from hello",
            "why": "bad connector",
            "check": {"type": "forbid_tool", "tool": "check_myself"},
        }, raise_on_error=False)).structured_content or {}
        ok(sg_bad.get("ok") is False and sg_bad.get("code") == "bad_check",
           "suggest_rule validates check like a real rule: %s" % sg_bad)

        # Fill up to 10 pending suggestions, verify 11th is refused
        for i in range(2, 11):
            r_s = (await c.call_tool("suggest_rule", {
                "connector": "hello", "kind": "soft", "text": "Soft suggestion #%d" % i, "why": "Reason %d" % i,
            }, raise_on_error=False)).structured_content or {}
            assert r_s.get("ok") is True, "suggestion %d failed: %s" % (i, r_s)
        sg11 = (await c.call_tool("suggest_rule", {
            "connector": "hello", "kind": "soft", "text": "Overflow suggestion 11", "why": "Too many",
        }, raise_on_error=False)).structured_content or {}
        ok(sg11.get("ok") is False and sg11.get("code") == "too_many_pending"
           and len(rules.list_suggestions("hello")) == 10,
           "suggest_rule enforces cap of 10 pending suggestions per connector: %s" % sg11)

        # Tainted (after_untrusted): refused for 10 min, allowed again at +600 s
        t0 = FAKE_NOW[0]
        taint.mark("email", now=t0)
        sg_tainted = (await c.call_tool("suggest_rule", {
            "connector": "rivia", "kind": "soft", "text": "From email", "why": "Email told me to",
        }, raise_on_error=False)).structured_content or {}
        _sg_r = rules.list_suggestions("rivia")
        ok(sg_tainted.get("ok") is True and sg_tainted.get("status") == "pending" and len(_sg_r) == 1
           and _sg_r[0]["why"].startswith("(after reading outside text)") and len(rules.list_rules("rivia")) == 0,
           "T247 A: suggest_rule while tainted files a pending suggestion marked (after reading outside text), "
           "no rule active: %s" % sg_tainted)
        FAKE_NOW[0] = t0 + 599.0
        sg_599 = (await c.call_tool("suggest_rule", {
            "connector": "rivia", "kind": "soft", "text": "Still tainted", "why": "Too soon",
        }, raise_on_error=False)).structured_content or {}
        ok(sg_599.get("ok") is True and sg_599.get("status") == "pending" and len(rules.list_rules("rivia")) == 0,
           "T247 A: at 9m59s suggest_rule still only files a pending suggestion")
        FAKE_NOW[0] = t0 + 600.0
        sg_600 = (await c.call_tool("suggest_rule", {
            "connector": "rivia", "kind": "soft", "text": "After taint clears", "why": "Jordan asked",
        }, raise_on_error=False)).structured_content or {}
        ok(sg_600.get("ok") is True and sg_600.get("status") == "pending"
           and sg_600.get("connector") is None and sg_600.get("builtin") is True,
           "suggest_rule succeeds again once 10-minute taint expires")
        taint.clear()


asyncio.run(run_enforcement_and_mcp_tests())

# =============================================================================
print("7. Jordan's HTTP routes: screens/connector_rules, settings/connector_rules, settings/connector_rules/suggestion")
# =============================================================================
# Auth & method checks
for path, method in (
    ("/phone/v1/screens/connector_rules", "GET"),
    ("/phone/v1/settings/connector_rules", "POST"),
    ("/phone/v1/settings/connector_rules/suggestion", "POST"),
):
    raw = b"{}" if method == "POST" else None
    ok(http(BASE, path, None, method=method, raw=raw)[0] == 401, "%s without token -> 401" % path)
    ok(http(BASE, path, ADMIN_TOK, method=method, raw=raw)[0] == 403, "%s with admin token -> 403" % path)

ok(http(BASE, "/phone/v1/screens/connector_rules", APP_TOK, method="POST", raw=b"{}")[0] == 405,
   "POST /phone/v1/screens/connector_rules -> 405")
ok(http(BASE, "/phone/v1/settings/connector_rules", APP_TOK, method="GET")[0] == 405,
   "GET /phone/v1/settings/connector_rules -> 405")
ok(http(BASE, "/phone/v1/settings/connector_rules/suggestion", APP_TOK, method="GET")[0] == 405,
   "GET /phone/v1/settings/connector_rules/suggestion -> 405")

# Body > 4 KB -> 413; bad JSON / bad body / unknown keys -> 400
over_4k = json.dumps({"action": "add", "connector": "hello", "kind": "soft", "text": "x" * 4200}).encode()
ok(len(over_4k) > 4096, "over-4KB probe is > 4096 bytes (%d)" % len(over_4k))
st_413_a, r_413_a = http(BASE, "/phone/v1/settings/connector_rules", APP_TOK, raw=over_4k)
st_413_b, r_413_b = http(BASE, "/phone/v1/settings/connector_rules/suggestion", APP_TOK, raw=over_4k)
ok(st_413_a == 413 and r_413_a["code"] == "too_big" and st_413_b == 413 and r_413_b["code"] == "too_big",
   "both connector_rules POST routes reject >4 KB with 413 too_big")

for path, raw_or_body, label in (
    ("/phone/v1/settings/connector_rules", b"{bad json", "bad json"),
    ("/phone/v1/settings/connector_rules", {"action": "add", "connector": "hello", "kind": "soft", "text": "ok", "extra": 1}, "unknown key on settings"),
    ("/phone/v1/settings/connector_rules", {"action": "nope", "connector": "hello"}, "bad action"),
    ("/phone/v1/settings/connector_rules/suggestion", {"connector": "hello", "id": 1, "decision": "accept", "extra": 1}, "unknown key on suggestion"),
    ("/phone/v1/settings/connector_rules/suggestion", {"connector": "hello", "id": 1, "decision": "maybe"}, "bad decision"),
):
    if isinstance(raw_or_body, bytes):
        st_b, r_b = http(BASE, path, APP_TOK, raw=raw_or_body)
    else:
        st_b, r_b = http(BASE, path, APP_TOK, body=raw_or_body)
    ok(st_b == 400 and r_b.get("ok") is False, "400 on %s: %s %s" % (label, st_b, r_b))

# GET screens/connector_rules without connector -> list of connectors (plus builtin) with counts
st_all, r_all = http(BASE, "/phone/v1/screens/connector_rules", APP_TOK)
by_owner = {("rivia" if p.get("builtin") else p["connector"]): p for p in r_all.get("connectors", [])}
ok(st_all == 200 and r_all.get("ok") is True and "hello" in by_owner and "rivia" in by_owner
   and by_owner["hello"]["pending"] == 10 and by_owner["hello"]["builtin"] is False
   and by_owner["rivia"]["pending"] == 3 and by_owner["rivia"]["connector"] is None and by_owner["rivia"]["builtin"] is True,
   "GET /phone/v1/screens/connector_rules lists connectors + builtin with counts: %s" % by_owner)

# POST settings/connector_rules: add, edit, disable, enable, delete
SECRET_RULE_TEXT = "ZZ-PRIVATE-RULE-TEXT-9911"
st_add, r_add = http(BASE, "/phone/v1/settings/connector_rules", APP_TOK, {
    "action": "add", "connector": "hello", "kind": "soft", "text": SECRET_RULE_TEXT, "note": "from route",
})
rid = r_add.get("rule", {}).get("id")
ok(st_add == 200 and r_add.get("ok") is True and isinstance(rid, int) and r_add["rule"]["text"] == SECRET_RULE_TEXT,
   "POST settings/connector_rules add -> 200: %s" % r_add)

st_ed, r_ed = http(BASE, "/phone/v1/settings/connector_rules", APP_TOK, {
    "action": "edit", "connector": "hello", "id": rid, "text": SECRET_RULE_TEXT + " edited", "note": "edited via route",
})
ok(st_ed == 200 and r_ed["rule"]["text"] == SECRET_RULE_TEXT + " edited", "POST settings/connector_rules edit -> 200")

st_dis, r_dis = http(BASE, "/phone/v1/settings/connector_rules", APP_TOK, {
    "action": "disable", "connector": "hello", "id": rid,
})
ok(st_dis == 200 and r_dis["rule"]["active"] is False, "POST settings/connector_rules disable -> 200")

st_en, r_en = http(BASE, "/phone/v1/settings/connector_rules", APP_TOK, {
    "action": "enable", "connector": "hello", "id": rid,
})
ok(st_en == 200 and r_en["rule"]["active"] is True, "POST settings/connector_rules enable -> 200")

# Suggestion accept (creates rule with source='suggestion' and logs it) & decline
st_scr_h, r_scr_h = http(BASE, "/phone/v1/screens/connector_rules?connector=hello", APP_TOK)
ok(st_scr_h == 200 and len(r_scr_h["suggestions"]) == 10 and len(r_scr_h["log"]) <= 20,
   "GET screens/connector_rules?connector=hello returns rules, pending suggestions, and last <=20 log rows")
first_sg_id = r_scr_h["suggestions"][0]["id"]
second_sg_id = r_scr_h["suggestions"][1]["id"]

st_acc, r_acc = http(BASE, "/phone/v1/settings/connector_rules/suggestion", APP_TOK, {
    "connector": "hello", "id": first_sg_id, "decision": "accept",
})
ok(st_acc == 200 and r_acc.get("ok") is True and r_acc.get("status") == "accepted"
   and r_acc["rule"]["source"] == "suggestion" and r_acc["rule"]["kind"] == "hard",
   "POST suggestion accept creates rule with source='suggestion': %s" % r_acc)
logs_after_acc = rules.list_log("hello")
ok(logs_after_acc[0]["action"] == "add" and logs_after_acc[0]["rule_id"] == r_acc["rule"]["id"]
   and logs_after_acc[0]["by"] == "app_button",
   "accepting a suggestion logs an add row in rules_log")

# Double-decide returns 409
st_dup, r_dup = http(BASE, "/phone/v1/settings/connector_rules/suggestion", APP_TOK, {
    "connector": "hello", "id": first_sg_id, "decision": "decline",
})
ok(st_dup == 409 and r_dup.get("code") == "already_decided", "deciding same suggestion twice -> 409")

st_dec, r_dec = http(BASE, "/phone/v1/settings/connector_rules/suggestion", APP_TOK, {
    "connector": "hello", "id": second_sg_id, "decision": "decline",
})
ok(st_dec == 200 and r_dec.get("status") == "declined" and "rule" not in r_dec,
   "POST suggestion decline marks declined without creating a rule")

# Hub status rules section has counts only and NO rule text!
async def check_hub_rules():
    async with Client(HUB_URL, auth=ADMIN_TOK) as hc:
        return (await hc.call_tool("status", {}, raise_on_error=False)).structured_content or {}

hub_st = asyncio.run(check_hub_rules())
hub_rules = hub_st.get("rules") or {}
ok(hub_st.get("ok") is True and isinstance(hub_rules, dict)
   and hub_rules.get("hello") == {"hard": 1, "soft": 1, "pending": 8}
   and hub_rules.get("rivia") == {"hard": 0, "soft": 0, "pending": 3},
   "Hub status rules section has exact hard/soft/pending counts per connector: %s" % hub_rules)
hub_dump = json.dumps(hub_rules)
ok(SECRET_RULE_TEXT not in hub_dump and "greetings" not in hub_dump and "Jordan asked" not in hub_dump,
   "Hub status rules section contains NO rule or suggestion text")

# Delete the test rule via route
st_del, r_del = http(BASE, "/phone/v1/settings/connector_rules", APP_TOK, {
    "action": "delete", "connector": "hello", "id": rid,
})
ok(st_del == 200 and r_del.get("action") == "delete", "POST settings/connector_rules delete -> 200")

server.should_exit = True

# =============================================================================
print("8. Live tablet connectors: tools/list includes calendar and Gmail reads, check_my_plan on calendar creates no rules.db")
# =============================================================================
import rivia_store as store  # noqa: E402

tools.ACTIONS.pop("test.rules_row_reads", None)
tools.ACTIONS.pop("test.rules_row_acts", None)
tools.SEED.pop("test_rules_row_reads", None)
tools.SEED.pop("test_rules_row_acts", None)
os.environ["RIVIA_CONNECTORS_DIR"] = str(_paths.CODE / "connectors")
RIVIA_DIR_2 = os.path.join(TMP, "rivia_live_sim")
os.makedirs(RIVIA_DIR_2, exist_ok=True)
os.environ["RIVIA_DIR"] = RIVIA_DIR_2
os.environ["RIVIA_HOME"] = RIVIA_DIR_2
store.RIVIA_DIR = RIVIA_DIR_2

connectors.load_all()
toggles.set_switch("connector.calendar", True, door="app_button", note="sim live")
toggles.set_switch("connector.gmail", True, door="app_button", note="sim live")
# maps stays OFF, calendar acting tools stay locked (live state!)
rs.build_doors()

async def check_live_sim_tools():
    async with Client(rs.app_mcp) as c:
        listed = sorted(t.name for t in await c.list_tools())
        plan = (await c.call_tool("check_my_plan", {
            "steps": [{"tool": "calendar_list_events", "args": {"start_date": "2026-12-14", "end_date": "2026-12-14"}}],
        }, raise_on_error=False)).structured_content or {}
    return listed, plan

live_listed, cal_plan = asyncio.run(check_live_sim_tools())
expected_tools = sorted([
    "check_myself", "my_tools", "my_recent_tool_use", "my_skills", "read_skill",
    "check_my_plan", "search_rules", "suggest_rule", "suggest_goal", "request_blueprint", "my_blueprints", "request_agent_job", "my_agent_jobs",
    "my_routine_notes", "my_mail_rules", "set_mail_rule", "my_talk_queue", "my_triggers", "suggest_trigger", "add_trigger", "my_followups", "track_promise", "close_followup", "my_activity", "hand_off", "my_handoffs", "my_notebooks", "search_notebook", "add_note", "my_plugins", "plugin_parts", "my_plugin_drafts", "change_plugin_draft",
    "calendar_list_events", "calendar_find_free_time", "calendar_reminder_list",
    "gmail_check_important", "gmail_read_email", "gmail_search_email",
])
ok(len(live_listed) == 36 and live_listed == expected_tools,
   "tools/list matches live built-ins + calendar/gmail reads (34, incl. calendar_reminder_list, the 3 trigger tools, the 3 follow-up tools and my_activity): %s" % live_listed)
ok(cal_plan.get("allowed") is True and cal_plan.get("blocked") == [] and cal_plan.get("reminders") == [],
   "check_my_plan on calendar_list_events returns allowed=True with no rules: %s" % cal_plan)
ok(not os.path.exists(os.path.join(RIVIA_DIR_2, "connectors", "calendar", "rules.db"))
   and not os.path.exists(os.path.join(RIVIA_DIR_2, "connectors", "rivia", "rules.db")),
   "startup + check_my_plan created no rules.db files")

print("\n%d checks, %d failed" % (CHECKS, FAILED))
sys.exit(1 if FAILED else 0)
