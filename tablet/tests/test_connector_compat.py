#!/usr/bin/env python3
"""Phase-1 connector-rename compatibility & migration tests (T090 / T094, specs 3.2, 3.4, 3.5, 4, 5.1, 5.2, 7).

Verifies:
  1. Exact golden response comparison for all 8 legacy phone routes against fixtures recorded from live main 04ca2c5
     (exact keys, key order, values, titles, env names, messages, error codes; only dynamic ids/timestamps normalized).
  2. Real switch-ID boundary tests: starts off, POST app.hello=true turns it on and replies with app.hello,
     unknown app.<id> preserves sent id, env_off reports RIVIA_APPS, both forms accepted, ping routes keep old + new.
  3. Stored data migration: old keys read, only new keys written (toggles.json, apps_settings.json, skill.json,
     routine.json, manifest.json depends, today.db meta), while seeded *_edits.jsonl history stays untouched.
  4. Legacy MCP parameter alias (plugin= alongside connector=) with real multi-owner filtering on search_rules,
     suggest_rule new connector= arg & reply field names, and needs_google_permission keeping 'app' + adding 'connector'.
  5. Legacy env vars (RIVIA_APPS, RIVIA_APPS_DIR) read when new env vars are unset, overridden by new env vars.
  6. Data-folder fallback: <RIVIA_DIR>/connectors/<name>/ falling back to <RIVIA_DIR>/apps/<name>/ when missing;
     fresh connectors write only to connectors/<name>/.
"""
import asyncio
import difflib
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile

_TMP = tempfile.mkdtemp(prefix="rivia_connector_compat_test_")
_HOME = os.path.join(_TMP, "home")
_RIVIA_DIR = os.path.join(_HOME, "rivia")
_RIVIA_DOTDIR = os.path.join(_HOME, ".rivia")
os.makedirs(_RIVIA_DIR, exist_ok=True)
os.makedirs(_RIVIA_DOTDIR, exist_ok=True)

os.environ["HOME"] = _HOME
os.environ["RIVIA_DIR"] = _RIVIA_DIR
os.environ["RIVIA_HOME"] = _RIVIA_DIR
os.environ["RIVIA_DOTDIR"] = _RIVIA_DOTDIR
os.environ["RIVIA_DB"] = os.path.join(_TMP, "auth.db")
os.environ["RIVIA_ADMIN_TOKEN_PATH"] = os.path.join(_RIVIA_DOTDIR, "admin.token")
os.environ["RIVIA_GOOGLE_TOKEN_PATH"] = os.path.join(_RIVIA_DOTDIR, "google_token.json")
os.environ["RIVIA_EMBED_MODEL"] = "none"
os.environ["RIVIA_ISSUER"] = "https://mcp.rivia.observer"
os.environ["RIVIA_JWT_KEY"] = "compat-test-jwt-secret-key-0123456789abcdef0123456789abcdef"
os.environ["RIVIA_SIGNIN_CHECK"] = "0"
os.environ["RIVIA_BODY_COLLECTOR"] = "0"
os.environ["RIVIA_DREAM"] = "0"
os.environ["RIVIA_ROUTINES"] = "0"

_TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
_TABLET_DIR = os.path.dirname(_TESTS_DIR)
_FIXTURES = os.path.join(_TESTS_DIR, "fixtures", "connectors")
_GOLDEN_DIR = os.path.join(_FIXTURES, "golden")

# Build an isolated connectors dir containing hello + a dependent connector using legacy depends [{"plugin": "hello"}]
# matching the exact fixture data recorded against live main 04ca2c5.
_CONN_ROOT = os.path.join(_TMP, "connectors")
os.makedirs(_CONN_ROOT, exist_ok=True)
shutil.copytree(os.path.join(_FIXTURES, "hello"), os.path.join(_CONN_ROOT, "hello"))

_DEP_DIR = os.path.join(_CONN_ROOT, "depper")
os.makedirs(_DEP_DIR, exist_ok=True)
with open(os.path.join(_DEP_DIR, "manifest.json"), "w", encoding="utf-8") as _f:
    json.dump({
        "name": "depper",
        "label": "Depper",
        "version": "1.0.0",
        "description": "Depends on hello for greeting checks.",
        "switch_title": "Depper connector",
        "module": "depper_connector.py",
        "remember_default": "none",
        "google_scopes": [],
        "depends": [{"plugin": "hello"}],
        "tools": [
            {
                "name": "depper_check",
                "fn": "check_status",
                "kind": "reads",
                "time_budget_s": 5,
                "description": "Read-only status check.",
                "summary": "check depper status",
            },
            {
                "name": "depper_act",
                "fn": "act",
                "summary_fn": "act_summary",
                "kind": "acts",
                "time_budget_s": 5,
                "description": "Act via depper.",
                "summary": "run depper act",
            },
        ],
    }, _f)
with open(os.path.join(_DEP_DIR, "depper_connector.py"), "w", encoding="utf-8") as _f:
    _f.write(
        "import rivia_appkit as kit\n"
        "\n"
        "def check_status() -> dict:\n"
        "    return kit.ok(ready=True)\n"
        "\n"
        "def act_summary(label: str = 'go') -> str:\n"
        "    return 'Depper act ' + str(label)\n"
        "\n"
        "def act(label: str = 'go') -> dict:\n"
        "    return kit.ok(acted=str(label))\n"
    )

os.environ["RIVIA_CONNECTORS_DIR"] = _CONN_ROOT
os.environ["RIVIA_CONNECTORS"] = "1"
os.environ.pop("RIVIA_APPS", None)
os.environ.pop("RIVIA_APPS_DIR", None)
os.environ["RIVIA_SKILLS_DIR"] = os.path.join(_TMP, "skills")
os.environ["RIVIA_ROUTINES_DIR"] = os.path.join(_TMP, "routines")
os.makedirs(os.environ["RIVIA_SKILLS_DIR"], exist_ok=True)
os.makedirs(os.environ["RIVIA_ROUTINES_DIR"], exist_ok=True)

for _d in (
    _TABLET_DIR,
    os.path.join(_TABLET_DIR, "core"),
    os.path.join(_TABLET_DIR, "doors"),
    os.path.join(_TABLET_DIR, "mind"),
    os.path.join(_TABLET_DIR, "memory"),
    os.path.join(_TABLET_DIR, "body"),
):
    if _d not in sys.path:
        sys.path.insert(0, _d)

from fastmcp import Client
from starlette.testclient import TestClient

import rivia_appkit as appkit
import rivia_auth as ra
import rivia_connector_compat as compat
import rivia_connector_settings as connector_settings
import rivia_connectors as connectors
import rivia_connectors_app as connectors_app
import rivia_dream as dream
import rivia_memory as memory
import rivia_routines as routines
import rivia_rules as rules
import rivia_server as rs
import rivia_skillbook as skillbook
import rivia_taint as taint
import rivia_toggles as toggles

_APP = rs.public_app()
_TOK = ra.mint_door_token("app", 1)["token"]
_HDR = {"Authorization": "Bearer " + _TOK}
_CLIENT = TestClient(_APP)

PASS = 0
FAIL = 0
FAILS = []

_TS_KEYS = frozenset({"at", "created", "updated", "created_at", "expires_at", "decided_at"})
_INT_ID_KEYS = frozenset({"id", "rule_id"})
_HEX16_RE = re.compile(r"^[0-9a-f]{16}$")


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ok   {name}")
    else:
        FAIL += 1
        FAILS.append(name)
        print(f"  FAIL {name}" + (f" -- {detail}" if detail else ""))


def _normalize_dynamic(obj, *, key=None):
    """Normalize ONLY dynamic ids (16-hex confirm ids, integer rule/log/suggestion ids) and numeric timestamps,
    preserving exact dict key order, exact string ids (like 'app.hello'), exact values and exact types."""
    if isinstance(obj, dict):
        return {k: _normalize_dynamic(v, key=k) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_normalize_dynamic(v) for v in obj]
    if key in _TS_KEYS and isinstance(obj, (int, float)) and not isinstance(obj, bool):
        return "<TS>"
    if key == "id" and isinstance(obj, str) and _HEX16_RE.match(obj):
        return "<CONFIRM_ID>"
    if key in _INT_ID_KEYS and isinstance(obj, int) and not isinstance(obj, bool):
        return "<INT_ID>"
    return obj


def _load_golden(name):
    path = os.path.join(_GOLDEN_DIR, name + ".json")
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _format_diff(expected_json, actual_json):
    lines = list(difflib.unified_diff(
        expected_json.splitlines(),
        actual_json.splitlines(),
        fromfile="golden(04ca2c5)",
        tofile="actual",
        lineterm="",
    ))
    return "\n    " + "\n    ".join(lines[:30])


def check_golden(label, resp, golden_name):
    """Compare HTTP status and full JSON reply (exact keys, exact key order, exact values) to recorded 04ca2c5 golden."""
    golden = _load_golden(golden_name)
    exp_status = golden["status"]
    exp_body = _normalize_dynamic(golden["body"])
    act_body = _normalize_dynamic(resp.json())
    exp_json = json.dumps(exp_body, indent=2)
    act_json = json.dumps(act_body, indent=2)
    matched = resp.status_code == exp_status and act_json == exp_json
    if matched:
        check(label, True)
    else:
        detail = f"status {resp.status_code} (expected {exp_status})"
        if act_json != exp_json:
            detail += _format_diff(exp_json, act_json)
        check(label, False, detail)


def check_golden_toggles_app_pieces(label, resp, golden_name):
    """Compare toggles status, top-level key order, problems, and connector/app pieces against recorded 04ca2c5 golden."""
    golden = _load_golden(golden_name)
    body = resp.json()
    act_rec = {
        "status": resp.status_code,
        "top_keys": list(body.keys()),
        "problems": body.get("problems"),
        "app_pieces": [
            p for p in body.get("pieces", [])
            if isinstance(p, dict) and (
                str(p.get("id", "")).startswith("app.")
                or str(p.get("id", "")).startswith("connector.")
            )
        ],
    }
    exp_json = json.dumps(golden, indent=2)
    act_json = json.dumps(act_rec, indent=2)
    if act_json == exp_json:
        check(label, True)
    else:
        check(label, False, _format_diff(exp_json, act_json))


async def _call_mcp(tool_name, args):
    async with Client(rs.app_mcp) as c:
        res = await c.call_tool(tool_name, args)
        return json.loads(res.content[0].text)


# =============================================================================
# 1. Exact golden tests for all 8 legacy phone routes (recorded from 04ca2c5)
# =============================================================================
print("1. Legacy phone route exact golden replies (all 8 routes vs 04ca2c5)")

# 1a. GET /phone/v1/screens/apps (both off, then hello on)
check_golden(
    "GET /phone/v1/screens/apps (off) matches 04ca2c5 golden",
    _CLIENT.get("/phone/v1/screens/apps", headers=_HDR),
    "screens_apps_off",
)

toggles.set_switch("app.hello", True, door="app_button")
check_golden(
    "GET /phone/v1/screens/apps (hello on) matches 04ca2c5 golden",
    _CLIENT.get("/phone/v1/screens/apps", headers=_HDR),
    "screens_apps_hello_on",
)

# 1b. POST /phone/v1/settings/apps (while hello_mark is still locked & remember is none -> non-empty changes)
check_golden(
    "POST /phone/v1/settings/apps remember matches 04ca2c5 golden",
    _CLIENT.post("/phone/v1/settings/apps", headers=_HDR, json={"app": "hello", "remember": "details"}),
    "settings_apps_remember",
)
check_golden(
    "POST /phone/v1/settings/apps unlock matches 04ca2c5 golden",
    _CLIENT.post("/phone/v1/settings/apps", headers=_HDR, json={"app": "hello", "tool": "hello_mark", "unlocked": True}),
    "settings_apps_unlock",
)
check_golden(
    "POST /phone/v1/settings/apps unknown_app 404 matches 04ca2c5 golden",
    _CLIENT.post("/phone/v1/settings/apps", headers=_HDR, json={"app": "ghost", "remember": "note"}),
    "settings_apps_unknown_app",
)
check_golden(
    "POST /phone/v1/settings/apps unknown_tool 404 matches 04ca2c5 golden",
    _CLIENT.post("/phone/v1/settings/apps", headers=_HDR, json={"app": "hello", "tool": "hello_nope", "unlocked": True}),
    "settings_apps_unknown_tool",
)
check_golden(
    "POST /phone/v1/settings/apps bad key 400 matches 04ca2c5 golden",
    _CLIENT.post("/phone/v1/settings/apps", headers=_HDR, json={"connector": "hello", "remember": "note"}),
    "settings_apps_bad_key",
)

# 1c. GET /phone/v1/screens/apps/pending + 1d. POST /phone/v1/settings/apps/confirm
toggles.set_switch("connector.depper", True, door="app_button")
connector_settings.set_unlocked("depper", "depper_act", True, door="app_button")

act_res = asyncio.run(_call_mcp("hello_mark", {"note": "golden"}))
check("hello_mark returns needs_confirm", act_res.get("status") == "needs_confirm", repr(act_res))
pid = act_res["confirm_id"]

check_golden(
    "GET /phone/v1/screens/apps/pending matches 04ca2c5 golden",
    _CLIENT.get("/phone/v1/screens/apps/pending", headers=_HDR),
    "screens_apps_pending",
)

toggles.set_switch("connector.hello", False, door="app_button")
check_golden(
    "POST /phone/v1/settings/apps/confirm switched_off 409 matches 04ca2c5 golden",
    _CLIENT.post("/phone/v1/settings/apps/confirm", headers=_HDR, json={"id": pid, "decision": "confirm"}),
    "settings_apps_confirm_switched_off",
)

toggles.set_switch("connector.hello", True, door="app_button")
dep_pid = asyncio.run(_call_mcp("depper_act", {"label": "wait"}))["confirm_id"]
toggles.set_switch("connector.hello", False, door="app_button")
check_golden(
    "POST /phone/v1/settings/apps/confirm needs 409 matches 04ca2c5 golden",
    _CLIENT.post("/phone/v1/settings/apps/confirm", headers=_HDR, json={"id": dep_pid, "decision": "confirm"}),
    "settings_apps_confirm_needs",
)

toggles.set_switch("connector.hello", True, door="app_button")
pid2 = asyncio.run(_call_mcp("hello_mark", {"note": "confirm-me"}))["confirm_id"]
dep_pid2 = asyncio.run(_call_mcp("depper_act", {"label": "decline-me"}))["confirm_id"]
check_golden(
    "POST /phone/v1/settings/apps/confirm 200 confirm matches 04ca2c5 golden",
    _CLIENT.post("/phone/v1/settings/apps/confirm", headers=_HDR, json={"id": pid2, "decision": "confirm"}),
    "settings_apps_confirm_ok",
)
check_golden(
    "POST /phone/v1/settings/apps/confirm 200 decline matches 04ca2c5 golden",
    _CLIENT.post("/phone/v1/settings/apps/confirm", headers=_HDR, json={"id": dep_pid2, "decision": "decline"}),
    "settings_apps_confirm_decline",
)

# 1e. POST /phone/v1/settings/apps/taint
check_golden(
    "POST /phone/v1/settings/apps/taint 200 matches 04ca2c5 golden",
    _CLIENT.post("/phone/v1/settings/apps/taint", headers=_HDR, json={"source": "notification"}),
    "settings_apps_taint_ok",
)
check_golden(
    "POST /phone/v1/settings/apps/taint 400 bad source matches 04ca2c5 golden",
    _CLIENT.post("/phone/v1/settings/apps/taint", headers=_HDR, json={"source": "bogus"}),
    "settings_apps_taint_bad",
)
taint.clear()

# 1f. POST /phone/v1/settings/plugin_rules
rr_add = _CLIENT.post("/phone/v1/settings/plugin_rules", headers=_HDR, json={
    "action": "add", "plugin": "hello", "kind": "soft", "text": "Always greet warmly.",
})
check_golden("POST /phone/v1/settings/plugin_rules add hello matches 04ca2c5 golden", rr_add, "settings_plugin_rules_add_hello")
rule_id = rr_add.json()["rule"]["id"]

check_golden(
    "POST /phone/v1/settings/plugin_rules add rivia matches 04ca2c5 golden",
    _CLIENT.post("/phone/v1/settings/plugin_rules", headers=_HDR, json={
        "action": "add", "plugin": "rivia", "kind": "soft", "text": "Keep general replies concise.",
    }),
    "settings_plugin_rules_add_rivia",
)
check_golden(
    "POST /phone/v1/settings/plugin_rules edit matches 04ca2c5 golden",
    _CLIENT.post("/phone/v1/settings/plugin_rules", headers=_HDR, json={
        "action": "edit", "plugin": "hello", "id": rule_id, "text": "Greet warmly and briefly.",
    }),
    "settings_plugin_rules_edit",
)
check_golden(
    "POST /phone/v1/settings/plugin_rules disable matches 04ca2c5 golden",
    _CLIENT.post("/phone/v1/settings/plugin_rules", headers=_HDR, json={
        "action": "disable", "plugin": "hello", "id": rule_id,
    }),
    "settings_plugin_rules_disable",
)
check_golden(
    "POST /phone/v1/settings/plugin_rules enable matches 04ca2c5 golden",
    _CLIENT.post("/phone/v1/settings/plugin_rules", headers=_HDR, json={
        "action": "enable", "plugin": "hello", "id": rule_id,
    }),
    "settings_plugin_rules_enable",
)
check_golden(
    "POST /phone/v1/settings/plugin_rules unknown_plugin 404 matches 04ca2c5 golden",
    _CLIENT.post("/phone/v1/settings/plugin_rules", headers=_HDR, json={
        "action": "add", "plugin": "ghost", "kind": "soft", "text": "Nope.",
    }),
    "settings_plugin_rules_unknown",
)

# 1g. GET /phone/v1/screens/plugin_rules
check_golden(
    "GET /phone/v1/screens/plugin_rules overview matches 04ca2c5 golden",
    _CLIENT.get("/phone/v1/screens/plugin_rules", headers=_HDR),
    "screens_plugin_rules_overview",
)
check_golden(
    "GET /phone/v1/screens/plugin_rules?plugin=hello matches 04ca2c5 golden",
    _CLIENT.get("/phone/v1/screens/plugin_rules?plugin=hello", headers=_HDR),
    "screens_plugin_rules_hello",
)
check_golden(
    "GET /phone/v1/screens/plugin_rules?plugin=rivia matches 04ca2c5 golden",
    _CLIENT.get("/phone/v1/screens/plugin_rules?plugin=rivia", headers=_HDR),
    "screens_plugin_rules_rivia",
)
check_golden(
    "GET /phone/v1/screens/plugin_rules?plugin=ghost 404 matches 04ca2c5 golden",
    _CLIENT.get("/phone/v1/screens/plugin_rules?plugin=ghost", headers=_HDR),
    "screens_plugin_rules_unknown",
)

# 1h. POST /phone/v1/settings/plugin_rules/suggestion
sug1 = rules.add_suggestion("hello", "soft", "Offer tea first.", "Jordan likes tea.")
sug2 = rules.add_suggestion("hello", "soft", "Offer coffee second.", "Jordan also likes coffee.")
check_golden(
    "POST /phone/v1/settings/plugin_rules/suggestion accept matches 04ca2c5 golden",
    _CLIENT.post("/phone/v1/settings/plugin_rules/suggestion", headers=_HDR, json={
        "plugin": "hello", "id": sug1["id"], "decision": "accept",
    }),
    "settings_plugin_rules_suggestion_accept",
)
check_golden(
    "POST /phone/v1/settings/plugin_rules/suggestion decline matches 04ca2c5 golden",
    _CLIENT.post("/phone/v1/settings/plugin_rules/suggestion", headers=_HDR, json={
        "plugin": "hello", "id": sug2["id"], "decision": "decline",
    }),
    "settings_plugin_rules_suggestion_decline",
)
check_golden(
    "POST /phone/v1/settings/plugin_rules/suggestion unknown_plugin 404 matches 04ca2c5 golden",
    _CLIENT.post("/phone/v1/settings/plugin_rules/suggestion", headers=_HDR, json={
        "plugin": "ghost", "id": 1, "decision": "accept",
    }),
    "settings_plugin_rules_suggestion_unknown",
)

check_golden(
    "POST /phone/v1/settings/plugin_rules delete matches 04ca2c5 golden",
    _CLIENT.post("/phone/v1/settings/plugin_rules", headers=_HDR, json={
        "action": "delete", "plugin": "hello", "id": rule_id,
    }),
    "settings_plugin_rules_delete",
)

# =============================================================================
# 2. Real switch-ID boundary tests (start OFF -> turn ON -> check reply & errors)
# =============================================================================
print("2. Real switch-ID boundary tests; phone screens emit app.<name>, legacy titles & RIVIA_APPS")

# Start explicitly OFF so the POST app.hello=true is a real OFF -> ON transition.
toggles.set_switch("connector.hello", False, door="app_button")
check(
    "hello starts OFF before POST /settings/toggles app.hello=true",
    toggles.runs("connector.hello") is False and toggles.runs("app.hello") is False,
)

rt_on = _CLIENT.post("/phone/v1/settings/toggles", headers=_HDR, json={"id": "app.hello", "on": True})
rt_on_body = rt_on.json()
rt_on_ids = {p["id"] for p in rt_on_body.get("pieces", [])}
rt_on_hello = [p for p in rt_on_body.get("pieces", []) if p.get("id") == "app.hello"]
check(
    "POST /settings/toggles app.hello=true turns hello ON and reply says app.hello (not connector.hello)",
    rt_on.status_code == 200
    and rt_on_body.get("ok") is True
    and toggles.runs("connector.hello") is True
    and toggles.runs("app.hello") is True
    and "app.hello" in rt_on_ids
    and "connector.hello" not in rt_on_ids
    and len(rt_on_hello) == 1
    and rt_on_hello[0]["state"] == "on"
    and rt_on_hello[0]["value"] is True,
    repr(rt_on_hello),
)
check_golden_toggles_app_pieces(
    "POST /settings/toggles app.hello=true app pieces match 04ca2c5 golden (titles 'Hello app'/'Depper app')",
    rt_on,
    "settings_toggles_on_hello",
)

# Unknown legacy switch id must keep the id the phone sent ('app.ghost', not 'connector.ghost').
check_golden(
    "POST /settings/toggles unknown app.ghost preserves sent id (matches 04ca2c5 golden)",
    _CLIENT.post("/phone/v1/settings/toggles", headers=_HDR, json={"id": "app.ghost", "on": True}),
    "settings_toggles_unknown",
)

# Master env off: phone toggles screen and 409 env_off reply must report RIVIA_APPS (not RIVIA_CONNECTORS).
os.environ["RIVIA_CONNECTORS"] = "0"
try:
    check_golden_toggles_app_pieces(
        "GET /screens/toggles with RIVIA_CONNECTORS=0 reports RIVIA_APPS & legacy titles (matches 04ca2c5 golden)",
        _CLIENT.get("/phone/v1/screens/toggles", headers=_HDR),
        "screens_toggles_env_off",
    )
    check_golden(
        "POST /settings/toggles with RIVIA_CONNECTORS=0 reports RIVIA_APPS in 409 env_off (matches 04ca2c5 golden)",
        _CLIENT.post("/phone/v1/settings/toggles", headers=_HDR, json={"id": "app.depper", "on": True}),
        "settings_toggles_env_off",
    )
finally:
    os.environ["RIVIA_CONNECTORS"] = "1"

# New switch-id form connector.hello also accepted and turns OFF; reply still emits app.hello for phone.
rt_off = _CLIENT.post("/phone/v1/settings/toggles", headers=_HDR, json={"id": "connector.hello", "on": False})
rt_off_ids = {p["id"] for p in rt_off.json().get("pieces", [])}
check(
    "POST /settings/toggles accepts connector.hello=false and reply emits app.hello",
    rt_off.status_code == 200
    and rt_off.json().get("ok") is True
    and "app.hello" in rt_off_ids
    and "connector.hello" not in rt_off_ids,
    repr(rt_off.json().get("ok")),
)
check("toggles.runs False after connector.hello off", toggles.runs("app.hello") is False and toggles.runs("connector.hello") is False)

rt_scr = _CLIENT.get("/phone/v1/screens/toggles", headers=_HDR).json()
piece_ids = {p["id"] for p in rt_scr["pieces"]}
check("GET /screens/toggles emits app.hello (not connector.hello)", "app.hello" in piece_ids and "connector.hello" not in piece_ids, repr(piece_ids))

r_ping = _CLIENT.get("/phone/v1/ping", headers=_HDR).json()
check("GET /ping switches emits app.hello", "app.hello" in r_ping["switches"] and "connector.hello" not in r_ping["switches"])
ping_routes = set(r_ping["routes"])
check(
    "GET /ping routes keeps old paths and adds new paths",
    {
        "/phone/v1/screens/apps",
        "/phone/v1/screens/apps/pending",
        "/phone/v1/settings/apps",
        "/phone/v1/settings/apps/confirm",
        "/phone/v1/settings/apps/taint",
        "/phone/v1/screens/plugin_rules",
        "/phone/v1/settings/plugin_rules",
        "/phone/v1/settings/plugin_rules/suggestion",
        "/phone/v1/screens/connectors",
        "/phone/v1/screens/connectors/pending",
        "/phone/v1/settings/connectors",
        "/phone/v1/settings/connectors/confirm",
        "/phone/v1/settings/connectors/taint",
        "/phone/v1/screens/connector_rules",
        "/phone/v1/settings/connector_rules",
        "/phone/v1/settings/connector_rules/suggestion",
    } <= ping_routes,
    repr(ping_routes),
)

# =============================================================================
# 3. Stored data: read old keys, write only new keys; *_edits.jsonl untouched
# =============================================================================
print("3. Stored data migration (read old & new, write only new, *_edits.jsonl history preserved)")

# 3a. toggles.json + toggles_edits.jsonl: seed legacy history, read & migrate, check history untouched
toggles_path = os.path.join(_RIVIA_DIR, "toggles.json")
toggles_log_path = toggles.log_path()
legacy_toggles_hist = (
    '{"action": "set", "at": 1700000001, '
    '"changes": [{"new": true, "old": false, "what": "app.hello"}], '
    '"note": "legacy toggle history", "who": "app_button"}\n'
)
with open(toggles_log_path, "w", encoding="utf-8") as _f:
    _f.write(legacy_toggles_hist)
with open(toggles_path, "w", encoding="utf-8") as _f:
    json.dump({"version": 1, "choices": {"app.hello": True}}, _f)

check("toggles.json reads legacy app.hello", toggles.runs("connector.hello") is True and toggles.runs("app.hello") is True)
check(
    "toggles_edits.jsonl untouched by reading legacy toggles.json",
    open(toggles_log_path, encoding="utf-8").read() == legacy_toggles_hist,
)
toggles.set_switch("app.depper", True, door="app_button")
with open(toggles_path, "r", encoding="utf-8") as _f:
    saved_toggles = json.load(_f)
check(
    "toggles.json writes only connector.* (no app.*)",
    saved_toggles["choices"].get("connector.hello") is True
    and saved_toggles["choices"].get("connector.depper") is True
    and not any(k.startswith("app.") for k in saved_toggles["choices"]),
    repr(saved_toggles),
)
toggles_log_after = open(toggles_log_path, encoding="utf-8").read()
check(
    "toggles_edits.jsonl preserves seeded legacy history verbatim after migration write",
    toggles_log_after.startswith(legacy_toggles_hist) and len(toggles_log_after.splitlines()) == 2,
    repr(toggles_log_after),
)

# 3b. apps_settings.json + apps_settings_edits.jsonl: seed legacy history, read & migrate, check history untouched
settings_path = os.path.join(_RIVIA_DIR, compat.SETTINGS_FILE_NAME)
settings_log_path = connector_settings.log_path()
legacy_settings_hist = (
    '{"action": "set", "app": "hello", "at": 1700000002, '
    '"changes": [{"new": "details", "old": "none", "what": "hello.remember"}], '
    '"note": "legacy settings history", "who": "app_button"}\n'
)
with open(settings_log_path, "w", encoding="utf-8") as _f:
    _f.write(legacy_settings_hist)
with open(settings_path, "w", encoding="utf-8") as _f:
    json.dump({"version": 1, "apps": {"hello": {"remember": "details", "unlocked": ["hello_mark"]}}}, _f)

check(
    "apps_settings.json reads legacy 'apps' key",
    connector_settings.get_remember("hello") == "details" and connector_settings.is_unlocked("hello", "hello_mark") is True,
)
check(
    "apps_settings_edits.jsonl untouched by reading legacy apps_settings.json",
    open(settings_log_path, encoding="utf-8").read() == legacy_settings_hist,
)
connector_settings.set_remember("hello", "note", door="app_button")
with open(settings_path, "r", encoding="utf-8") as _f:
    saved_settings = json.load(_f)
check(
    "apps_settings.json writes only 'connectors' key (no 'apps')",
    "connectors" in saved_settings and "apps" not in saved_settings
    and saved_settings["connectors"]["hello"]["remember"] == "note"
    and saved_settings["connectors"]["hello"]["unlocked"] == ["hello_mark"],
    repr(saved_settings),
)
settings_log_after = open(settings_log_path, encoding="utf-8").read()
check(
    "apps_settings_edits.jsonl preserves seeded legacy history verbatim after migration write",
    settings_log_after.startswith(legacy_settings_hist) and len(settings_log_after.splitlines()) == 2,
    repr(settings_log_after),
)

# 3c. skill.json with legacy "plugin" key
_LEGACY_SKILL_DIR = os.path.join(os.environ["RIVIA_SKILLS_DIR"], "legacy_skill")
os.makedirs(_LEGACY_SKILL_DIR, exist_ok=True)
with open(os.path.join(_LEGACY_SKILL_DIR, "skill.json"), "w", encoding="utf-8") as _f:
    json.dump({
        "name": "legacy_skill",
        "label": "Legacy Skill",
        "summary": "Skill stored with legacy plugin owner key.",
        "version": "1.0.0",
        "plugin": "hello",
        "uses_tools": ["hello_peek"],
        "author": "claude-code",
    }, _f)
with open(os.path.join(_LEGACY_SKILL_DIR, "skill.md"), "w", encoding="utf-8") as _f:
    _f.write("# Legacy Skill\nUse hello_peek to check hello marks concisely.\n")
skillbook.load_skills()
loaded_sk_map = {s["name"]: s for s in skillbook.status()}
loaded_sk = loaded_sk_map.get("legacy_skill")
check(
    "skill.json legacy 'plugin' key loads cleanly as connector owner",
    loaded_sk is not None and loaded_sk.get("valid") is True and loaded_sk.get("connector") == "hello",
    repr(loaded_sk),
)

# 3d. routine.json with legacy "plugin" key
_LEGACY_ROUT_DIR = os.path.join(os.environ["RIVIA_ROUTINES_DIR"], "legacy_rout")
os.makedirs(_LEGACY_ROUT_DIR, exist_ok=True)
with open(os.path.join(_LEGACY_ROUT_DIR, "routine.json"), "w", encoding="utf-8") as _f:
    json.dump({
        "name": "legacy_rout",
        "label": "Legacy Routine",
        "summary": "Routine stored with legacy plugin owner key.",
        "version": "1.0.0",
        "author": "claude-code",
        "plugin": "hello",
        "runs": {"type": "tool", "tool": "hello_peek", "args": {}},
        "schedule": {"daily_at": "08:00"},
    }, _f)
routines.load_routines()
loaded_rt_map = {rt["name"]: rt for rt in routines.loaded_routines()}
loaded_rt = loaded_rt_map.get("legacy_rout")
check(
    "routine.json legacy 'plugin' key loads cleanly as connector owner",
    loaded_rt is not None and loaded_rt.get("connector") == "hello",
    repr(loaded_rt),
)

# 3e. today.db tool row: reads legacy meta.app, writes meta.connector
toggles.set_switch("l9", True, door="app_button")
memory.log_tool(connector="hello", tool="hello_peek", text="new style log", now=1700000100.0)
conn = memory.today_open()
try:
    row_new = conn.execute("SELECT meta FROM events WHERE kind='tool' ORDER BY id DESC LIMIT 1").fetchone()
    meta_new = json.loads(row_new[0])
    check("memory.log_tool writes meta['connector'] and not meta['app']", meta_new.get("connector") == "hello" and "app" not in meta_new, repr(meta_new))
    # Seed a legacy meta={"app": "hello", "tool": "hello_peek"} row and verify dream reads it cleanly
    conn.execute(
        "INSERT INTO events (at, day, kind, text, text_hash, meta, logged_at) VALUES (?, '2026-12-17', 'tool', ?, 'h_old', ?, ?)",
        (1700000200.0, "old style log", json.dumps({"app": "hello", "tool": "hello_peek"}), 1700000200.0),
    )
    conn.commit()
finally:
    conn.close()
g = dream.gather(1700000300.0)
prompt_str, _skipped = dream.prompt_text(g)
check("dream.prompt_text reads legacy meta['app'] row", "Rivia used Hello: old style log" in prompt_str, prompt_str)
check("dream.prompt_text reads new meta['connector'] row", "Rivia used Hello: new style log" in prompt_str, prompt_str)

# =============================================================================
# 4. Rule search owner filtering, suggest_rule args/fields & needs_google_permission
# =============================================================================
print("4. MCP search_rules owner filtering, suggest_rule new/legacy args & needs_google_permission")

toggles.set_switch("connector.hello", True, door="app_button")
toggles.set_switch("connector.depper", True, door="app_button")

# Seed different counts of 'tea' rules across owners: hello=2, depper=1, rivia=0 (total=3).
rules.add_rule("hello", "soft", "Serve herbal tea after dinner.", by="app_button")
rules.add_rule("depper", "soft", "Check tea inventory before acting.", by="app_button")

sr_all = asyncio.run(_call_mcp("search_rules", {"query": "tea"}))
sr_hello_new = asyncio.run(_call_mcp("search_rules", {"query": "tea", "connector": "hello"}))
sr_hello_old = asyncio.run(_call_mcp("search_rules", {"query": "tea", "plugin": "hello"}))
sr_depper_new = asyncio.run(_call_mcp("search_rules", {"query": "tea", "connector": "depper"}))
sr_depper_old = asyncio.run(_call_mcp("search_rules", {"query": "tea", "plugin": "depper"}))
sr_rivia_new = asyncio.run(_call_mcp("search_rules", {"query": "tea", "connector": "rivia"}))
sr_rivia_old = asyncio.run(_call_mcp("search_rules", {"query": "tea", "plugin": "rivia"}))

check(
    "search_rules owner filter really filters across owners (all=3, hello=2, depper=1, rivia=0) for connector= and plugin=",
    sr_all.get("ok") is True
    and len(sr_all.get("rules", [])) == 3
    and len(sr_hello_new.get("rules", [])) == 2
    and len(sr_hello_old.get("rules", [])) == 2
    and len(sr_depper_new.get("rules", [])) == 1
    and len(sr_depper_old.get("rules", [])) == 1
    and len(sr_rivia_new.get("rules", [])) == 0
    and len(sr_rivia_old.get("rules", [])) == 0
    and all(r.get("connector") == "hello" and r.get("builtin") is False and "plugin" not in r for r in sr_hello_new["rules"])
    and all(r.get("connector") == "hello" and r.get("builtin") is False and "plugin" not in r for r in sr_hello_old["rules"])
    and all(r.get("connector") == "depper" and r.get("builtin") is False and "plugin" not in r for r in sr_depper_new["rules"])
    and all(r.get("connector") == "depper" and r.get("builtin") is False and "plugin" not in r for r in sr_depper_old["rules"]),
    repr({
        "all": len(sr_all.get("rules", [])),
        "hello_new": len(sr_hello_new.get("rules", [])),
        "hello_old": len(sr_hello_old.get("rules", [])),
        "depper_new": len(sr_depper_new.get("rules", [])),
        "depper_old": len(sr_depper_old.get("rules", [])),
        "rivia_new": len(sr_rivia_new.get("rules", [])),
        "rivia_old": len(sr_rivia_old.get("rules", [])),
    }),
)

# suggest_rule: verify new 'connector' arg, legacy 'plugin' alias, built-in 'rivia', and exact reply field names.
sg_new = asyncio.run(_call_mcp("suggest_rule", {
    "connector": "hello", "kind": "soft", "text": "Use concise greetings.", "why": "New connector arg test",
}))
check(
    "suggest_rule MCP accepts new connector= arg and returns exact new reply fields",
    sg_new.get("ok") is True
    and set(sg_new.keys()) == {"ok", "status", "connector", "builtin", "id", "say"}
    and sg_new["status"] == "pending"
    and sg_new["connector"] == "hello"
    and sg_new["builtin"] is False
    and isinstance(sg_new["id"], int)
    and "plugin" not in sg_new,
    repr(sg_new),
)

sg_rivia = asyncio.run(_call_mcp("suggest_rule", {
    "connector": "rivia", "kind": "soft", "text": "Stay calm during busy days.", "why": "Builtin test",
}))
check(
    "suggest_rule MCP for connector='rivia' returns connector=None, builtin=True (no plugin field)",
    sg_rivia.get("ok") is True
    and set(sg_rivia.keys()) == {"ok", "status", "connector", "builtin", "id", "say"}
    and sg_rivia["connector"] is None
    and sg_rivia["builtin"] is True
    and "plugin" not in sg_rivia,
    repr(sg_rivia),
)

sg_legacy = asyncio.run(_call_mcp("suggest_rule", {
    "plugin": "hello", "kind": "soft", "text": "Use polite closings.", "why": "Compat test",
}))
check(
    "suggest_rule MCP accepts legacy plugin= alias and returns new reply fields",
    sg_legacy.get("ok") is True
    and set(sg_legacy.keys()) == {"ok", "status", "connector", "builtin", "id", "say"}
    and sg_legacy["status"] == "pending"
    and sg_legacy["connector"] == "hello"
    and sg_legacy["builtin"] is False
    and "plugin" not in sg_legacy,
    repr(sg_legacy),
)

# needs_google_permission keeps 'app' and adds 'connector'
with open(os.environ["RIVIA_GOOGLE_TOKEN_PATH"], "w", encoding="utf-8") as _f:
    json.dump({
        "access_token": "ya29.fake-test-token",
        "refresh_token": "1//fake-refresh-token",
        "expires_at": 4102444800,
        "scope": "https://www.googleapis.com/auth/drive.file",
    }, _f)
gp_res = asyncio.run(_call_mcp("hello_cloud", {"item": "greeting"}))
check(
    "needs_google_permission keeps 'app' AND adds 'connector'",
    gp_res.get("status") == "needs_google_permission"
    and gp_res.get("app") == "hello"
    and gp_res.get("connector") == "hello",
    repr(gp_res),
)

# =============================================================================
# 5. Legacy env vars (RIVIA_APPS, RIVIA_APPS_DIR)
# =============================================================================
print("5. Legacy env var fallbacks (RIVIA_APPS, RIVIA_APPS_DIR)")

saved_env = {k: os.environ.get(k) for k in ("RIVIA_CONNECTORS", "RIVIA_APPS", "RIVIA_CONNECTORS_DIR", "RIVIA_APPS_DIR")}
try:
    os.environ.pop("RIVIA_CONNECTORS", None)
    os.environ["RIVIA_APPS"] = "0"
    check("RIVIA_APPS=0 disables connectors when RIVIA_CONNECTORS unset", connectors.connectors_enabled() is False)
    os.environ["RIVIA_CONNECTORS"] = "1"
    check("RIVIA_CONNECTORS=1 overrides RIVIA_APPS=0", connectors.connectors_enabled() is True)

    os.environ.pop("RIVIA_CONNECTORS_DIR", None)
    os.environ["RIVIA_APPS_DIR"] = "/tmp/legacy-apps-dir"
    check("RIVIA_APPS_DIR used when RIVIA_CONNECTORS_DIR unset", connectors.connectors_dir() == "/tmp/legacy-apps-dir")
    os.environ["RIVIA_CONNECTORS_DIR"] = _CONN_ROOT
    check("RIVIA_CONNECTORS_DIR overrides RIVIA_APPS_DIR", connectors.connectors_dir() == _CONN_ROOT)
finally:
    for k, v in saved_env.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v

# =============================================================================
# 6. Data-folder fallback (spec 5.2)
# =============================================================================
print("6. Data-folder fallback (<RIVIA_DIR>/connectors/<name> -> <RIVIA_DIR>/apps/<name>)")

# 6a. Fresh connector (neither folder exists) creates <RIVIA_DIR>/connectors/<name>/
fresh_dir = appkit.connector_dir("freshone")
check(
    "fresh connector creates connectors/freshone (not apps/freshone)",
    fresh_dir == os.path.join(_RIVIA_DIR, "connectors", "freshone")
    and os.path.isdir(fresh_dir)
    and not os.path.exists(os.path.join(_RIVIA_DIR, "apps", "freshone")),
    repr(fresh_dir),
)

# 6b. Existing legacy <RIVIA_DIR>/apps/<name>/ (no connectors/<name>/) -> falls back to apps/<name>/
legacy_only_dir = os.path.join(_RIVIA_DIR, "apps", "legacydb")
os.makedirs(legacy_only_dir, exist_ok=True)
legacy_db_path = os.path.join(legacy_only_dir, "store.db")
c_leg = sqlite3.connect(legacy_db_path)
c_leg.execute("CREATE TABLE kv (k TEXT PRIMARY KEY, v TEXT)")
c_leg.execute("INSERT INTO kv VALUES ('from', 'legacy_apps_dir')")
c_leg.commit()
c_leg.close()

resolved_leg = appkit.connector_dir("legacydb")
check(
    "connector_dir falls back to apps/legacydb when connectors/legacydb missing",
    resolved_leg == legacy_only_dir and not os.path.exists(os.path.join(_RIVIA_DIR, "connectors", "legacydb")),
    repr(resolved_leg),
)
with appkit.open_db("legacydb", "store.db") as db:
    val = db.execute("SELECT v FROM kv WHERE k='from'").fetchone()[0]
check("open_db reads data from legacy apps/legacydb/store.db", val == "legacy_apps_dir", repr(val))
check("rules.db_path falls back to apps/legacydb/rules.db", rules.db_path("legacydb") == os.path.join(legacy_only_dir, "rules.db"))
check("_connector_data_bytes sums legacy apps/legacydb", connectors._connector_data_bytes("legacydb") > 0)

# 6c. When both connectors/<name>/ and apps/<name>/ exist, connectors/<name>/ wins
new_both_dir = os.path.join(_RIVIA_DIR, "connectors", "legacydb")
os.makedirs(new_both_dir, exist_ok=True)
c_new = sqlite3.connect(os.path.join(new_both_dir, "store.db"))
c_new.execute("CREATE TABLE kv (k TEXT PRIMARY KEY, v TEXT)")
c_new.execute("INSERT INTO kv VALUES ('from', 'new_connectors_dir')")
c_new.commit()
c_new.close()

check(
    "connectors/legacydb wins when both connectors/ and apps/ exist",
    appkit.connector_dir("legacydb") == new_both_dir,
    repr(appkit.connector_dir("legacydb")),
)
with appkit.open_db("legacydb", "store.db") as db:
    val2 = db.execute("SELECT v FROM kv WHERE k='from'").fetchone()[0]
check("open_db reads from connectors/legacydb when both exist", val2 == "new_connectors_dir", repr(val2))

shutil.rmtree(_TMP, ignore_errors=True)

if FAILS:
    print("\nFailed checks summary:")
    for _m in FAILS:
        print(_m)
print(f"\nResult: {PASS} passed, {FAIL} failed")
sys.exit(0 if FAIL == 0 else 1)
