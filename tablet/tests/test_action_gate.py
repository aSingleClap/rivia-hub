"""T159 / wl-gate: one gate for everything she does (contract coord/specs/w2-action-gate.md).

PART 1 (written first, before the gate existed): the table. Every connector tool x skill mode x taint x paused x origin
x rule gives exactly the outcome it gave on the code BEFORE the gate, with no gate setting touched. The expected
outcomes are not computed by the new code: they were recorded from the pre-gate wrapper into
tests/fixtures/action_gate_golden.json (run `python tests/test_action_gate.py --record` ONLY on pre-gate code).
Later parts: the gate's own rules, the second-model check (through a fake), the app-only door and the routes.

Throwaway HOME, RIVIA_DIR and connectors; never touches ~/rivia, ~/.rivia or live code. No network, no Gemini.
    python tests/test_action_gate.py
"""
import json
import os
import sqlite3
import sys
import tempfile
import time

RECORD = "--record" in sys.argv
TMP = tempfile.mkdtemp()
DOT = os.path.join(TMP, "dot")
os.makedirs(DOT, mode=0o700)
RIVIA_DIR = os.path.join(TMP, "rivia")
os.makedirs(os.path.join(RIVIA_DIR, "logs"), exist_ok=True)
os.makedirs(os.path.join(RIVIA_DIR, "state"), exist_ok=True)
CONN_DIR = os.path.join(TMP, "connectors")

for _k in [k for k in os.environ if k.startswith("GIT_")]:
    os.environ.pop(_k, None)
os.environ.update(
    HOME=TMP,
    RIVIA_DIR=RIVIA_DIR,
    RIVIA_HOME=RIVIA_DIR,
    RIVIA_DOTDIR=DOT,
    RIVIA_DB=os.path.join(TMP, "auth.db"),
    RIVIA_ADMIN_TOKEN_PATH=os.path.join(DOT, "admin.token"),
    RIVIA_GOOGLE_TOKEN_PATH=os.path.join(DOT, "google_token.json"),
    RIVIA_CONNECTORS_DIR=CONN_DIR,
    RIVIA_SIGNIN_CHECK="0",
    RIVIA_BODY_COLLECTOR="0",
    RIVIA_DREAM="0",
    GEMINI_API_KEY="fake-test-key-never-sent",
    GIT_CONFIG_GLOBAL="/dev/null",
    GIT_CONFIG_NOSYSTEM="1",
)
for _k in ("RIVIA_CONNECTORS", "RIVIA_APPS", "RIVIA_APPS_DIR", "RIVIA_TRUST_KILL", "RIVIA_AGENT_WORK"):
    os.environ.pop(_k, None)

import _paths  # noqa: E402  (tests/_paths.py: where the code is)
_paths.add_code_to_path()

FAILED = []
CHECKS = 0


def ok(cond, label):
    global CHECKS
    CHECKS += 1
    if cond:
        print("  ok ·", label)
    else:
        print("FAIL ·", label)
        FAILED.append(label)


BODY = '''import time
import rivia_appkit as kit


def _hit(tool):
    con = kit.open_db("CONNNAME")
    con.execute("create table if not exists ran(t real, tool text)")
    con.execute("insert into ran values(?, ?)", (time.time(), tool))
    con.close()
    return kit.ok(did=tool)


def _say(note="x"):
    return "Do something: %s" % note


def act(note="x"):
    return _hit("act")


def look(note="x"):
    return _hit("look")
'''

# The real shipped tool names and kinds (the test below fails if a shipped manifest has a tool this table doesn't cover).
CALENDAR = {   # tool -> (kind, action_kind)
    "calendar_list_events": ("reads", None), "calendar_find_free_time": ("reads", None),
    "calendar_reminder_list": ("reads", None),
    "calendar_add_event": ("acts", "add_own"), "calendar_change_event": ("acts", "change_own"),
    "calendar_delete_event": ("acts", "delete_own"), "calendar_reminder_add": ("acts", "add_own"),
    "calendar_reminder_delete": ("acts", "delete_own"),
}
XTRA = {   # throwaway: an unreviewed acting tool, a hard-worded one, a locked one, an untrusted read
    "xtra_do_thing": ("acts", "other"), "xtra_send_note": ("acts", "message_out"), "xtra_locked_thing": ("acts", "other"),
    "xtra_read_mail": ("reads", None),
}
ALL_TOOLS = dict(CALENDAR, **XTRA)


def _tool(name, kind, akind):
    fn = "look" if kind == "reads" else "act"
    t = {"name": name, "fn": fn, "kind": kind, "time_budget_s": 5, "description": "Test-only %s." % name,
         "summary": "do %s" % name}
    if kind == "acts":
        t["summary_fn"] = "_say"
    if name == "xtra_read_mail":
        t["untrusted_output"] = True
    if akind and not RECORD:
        t["action_kind"] = akind
    return t


def _write_connector(name, tools):
    d = os.path.join(CONN_DIR, name)
    os.makedirs(d, exist_ok=True)
    mod = "%s_connector.py" % name
    with open(os.path.join(d, mod), "w") as f:
        f.write(BODY.replace("CONNNAME", name))
    with open(os.path.join(d, "manifest.json"), "w") as f:
        json.dump({"name": name, "label": name, "version": "1.0.0", "description": "Test-only connector.",
                   "switch_title": "%s connector" % name, "module": mod, "remember_default": "none",
                   "google_scopes": [], "tools": [_tool(n, k, a) for n, (k, a) in tools.items()]}, f)


os.makedirs(CONN_DIR)
_write_connector("calendar", CALENDAR)
_write_connector("xtra", XTRA)

import rivia_connector_settings as csettings  # noqa: E402
import rivia_connectors as connectors  # noqa: E402
import rivia_registry as reg  # noqa: E402
import rivia_rules as rules  # noqa: E402
import rivia_skills as skills  # noqa: E402
import rivia_toggles as toggles  # noqa: E402
import rivia_trust as trust  # noqa: E402

loaded = {r["name"]: r for r in connectors.load_all()}
for _c in ("calendar", "xtra"):
    toggles.set_switch("connector.%s" % _c, True, door="app_button", note="t159")
for _t, (_k, _a) in ALL_TOOLS.items():
    if _k == "acts" and _t != "xtra_locked_thing":
        csettings.set_unlocked(_t.split("_", 1)[0], _t, True, door="app_button", note="t159")

# The calendar tools count as reviewed only for the connector installed in the code folder; the throwaway stands in.
_ORIG_INSTALLED = connectors.is_installed_connector
connectors.is_installed_connector = lambda n: n == "calendar" or _ORIG_INSTALLED(n)

BODY_DB = os.path.join(RIVIA_DIR, "body.db")


def set_mode(tool, mode):
    c = sqlite3.connect(BODY_DB)
    c.execute("create table if not exists skill_modes(skill text primary key, mode integer not null check (mode between 1 "
              "and 3), set_at real not null, door text not null, note text)")
    c.execute("insert or replace into skill_modes values(?, ?, ?, 'app_button', 't159')", ("tool:" + tool, mode, time.time()))
    c.commit()
    c.close()


def ran():
    rows = []
    root = os.path.join(RIVIA_DIR, "connectors")
    for sub in sorted(os.listdir(root)) if os.path.isdir(root) else []:
        for f in sorted(os.listdir(os.path.join(root, sub))):
            if f.endswith(".db"):
                c = sqlite3.connect(os.path.join(root, sub, f))
                try:
                    rows += c.execute("select t, tool from ran").fetchall()
                except sqlite3.OperationalError:
                    pass
                finally:
                    c.close()
    return [t for _x, t in sorted(rows)]


def clear_marks():
    root = os.path.join(RIVIA_DIR, "connectors")
    for sub in sorted(os.listdir(root)) if os.path.isdir(root) else []:
        for f in sorted(os.listdir(os.path.join(root, sub))):
            if f.endswith(".db"):
                c = sqlite3.connect(os.path.join(root, sub, f))
                try:
                    c.execute("delete from ran")
                    c.commit()
                except sqlite3.OperationalError:
                    pass
                finally:
                    c.close()


def classify(res):
    if not isinstance(res, dict):
        return "odd"
    if res.get("status") == "needs_confirm":
        return "ask"
    if res.get("ok") is True:
        return "run"
    return str(res.get("code") or "fail")


def drive(tool, *, mode, taint, paused, origin, rule):
    """One call of one tool in one situation, through the real wrapper. Returns the outcome word."""
    set_mode(tool, mode)
    connectors.clear_taint()
    if taint:
        connectors.record_taint("email")
    fake_eval = lambda steps, **kw: {"allowed": True, "blocked": [], "reminders": [],
                                     "needs_confirm": ([{"tool": tool}] if rule else [])}
    clear_marks()
    real_eval, real_paused = rules.evaluate, connectors.agent_pause.is_paused
    rules.evaluate = fake_eval
    connectors.agent_pause.is_paused = lambda now=None: bool(paused)
    try:
        with rules.origin_context(origin):
            res = reg.call_tool_guarded(tool, {"note": "x"})
    finally:
        rules.evaluate, connectors.agent_pause.is_paused = real_eval, real_paused
        connectors.clear_taint()
    word = classify(res)
    if word == "run" and ran() != [("act" if ALL_TOOLS[tool][0] == "acts" else "look")]:
        word = "run-but-body-did-not-run"
    return word


MATRIX = [(t, m, ta, pa, o, ru)
          for t in sorted(ALL_TOOLS)
          for m in ((1, 2, 3) if ALL_TOOLS[t][0] == "acts" else (1,))
          for ta in (False, True) for pa in (False, True)
          for o in ("chat", "routine", "goal") for ru in (False, True)]


def key_of(row):
    return "%s|m%d|taint=%d|paused=%d|%s|rule=%d" % (row[0], row[1], row[2], row[3], row[4], row[5])


GOLDEN_PATH = str(_paths.FIXTURES / "action_gate_golden.json")

print("1. The table: %d situations, outcome through the real wrapper" % len(MATRIX))
ok(all(loaded[c]["ok"] for c in ("calendar", "xtra")), "throwaway calendar and xtra connectors load: %s" % [
    loaded[c].get("error") for c in ("calendar", "xtra")])
table = {key_of(r): drive(r[0], mode=r[1], taint=r[2], paused=r[3], origin=r[4], rule=r[5]) for r in MATRIX}

if RECORD:
    with open(GOLDEN_PATH, "w") as f:
        json.dump(table, f, indent=1, sort_keys=True)
    print("recorded %d outcomes to %s" % (len(table), GOLDEN_PATH))
    sys.exit(0)

with open(GOLDEN_PATH) as f:
    GOLDEN = json.load(f)
ok(set(GOLDEN) == set(table), "the golden table and this run cover the same %d situations" % len(GOLDEN))
diffs = sorted(k for k in GOLDEN if GOLDEN.get(k) != table.get(k))
ok(not diffs, "no gate setting touched: all %d outcomes equal the pre-gate ones (differences: %s)" % (len(GOLDEN), diffs[:5]))
seen = {}
for k, v in GOLDEN.items():
    seen[v] = seen.get(v, 0) + 1
ok({"run", "ask", "locked"} <= set(seen), "the table holds runs, cards and locked refusals: %s" % seen)
# The shape of the table is the policy today; pin its meaning so a recording of broken code can't pass quietly.
ok(table["calendar_add_event|m3|taint=0|paused=0|chat|rule=0"] == "run", "reviewed tool raised to mode 3 runs")
ok(table["calendar_add_event|m1|taint=0|paused=0|chat|rule=0"] == "ask", "mode 1 asks")
ok(table["calendar_add_event|m3|taint=1|paused=0|chat|rule=0"] == "ask", "taint asks")
ok(table["calendar_add_event|m3|taint=0|paused=1|chat|rule=0"] == "ask", "paused asks")
ok(table["calendar_add_event|m3|taint=0|paused=0|goal|rule=0"] == "ask", "goal origin asks")
ok(table["calendar_delete_event|m3|taint=0|paused=0|chat|rule=0"] == "ask", "a delete is hard: mode cap 1, always asks")
ok(table["xtra_do_thing|m3|taint=0|paused=0|chat|rule=0"] == "ask", "an unreviewed acting tool always asks")
ok(table["xtra_locked_thing|m3|taint=0|paused=0|chat|rule=0"] == "locked", "a locked tool stays locked")

print()
print("%d checks, %d failed" % (CHECKS, len(FAILED)))
sys.exit(1 if FAILED else 0)
