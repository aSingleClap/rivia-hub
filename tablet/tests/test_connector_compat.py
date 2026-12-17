#!/usr/bin/env python3
"""Phase-1 connector-rename compatibility & migration tests (T090, specs 3.2, 3.4, 3.5, 4, 5.1, 5.2).

Verifies:
  1. Golden response shapes for all 8 legacy phone routes (old field names, error codes, messages, app.<name> switch ids).
  2. Both switch-id forms (app.<name> and connector.<name>) accepted; phone toggles/ping emit app.<name>.
  3. Stored data: old keys read, only new keys written (toggles.json, apps_settings.json, skill.json, routine.json,
     manifest.json depends, today.db meta).
  4. Legacy MCP parameter alias (plugin= alongside connector=) and needs_google_permission keeping 'app' + adding 'connector'.
  5. Legacy env vars (RIVIA_APPS, RIVIA_APPS_DIR) read when new env vars are unset, overridden by new env vars.
  6. Data-folder fallback: <RIVIA_DIR>/connectors/<name>/ falling back to <RIVIA_DIR>/apps/<name>/ when missing;
     fresh connectors write only to connectors/<name>/.
"""
import asyncio
import json
import os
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

# Build an isolated connectors dir containing hello + a dependent connector using legacy depends [{"plugin": "hello"}]
# plus a Google-scoped connector to check needs_google_permission.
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
        "description": "Connector depending on hello via legacy plugin key.",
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


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ok   {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}" + (f" -- {detail}" if detail else ""))


def _reset_switches():
    for cname in ("hello", "depper"):
        sid = f"connector.{cname}"
        if sid in toggles.BY_ID:
            toggles.set_switch(sid, False, door="app_button")
    taint.clear()


# =============================================================================
# 1. Golden tests for all 8 legacy phone routes
# =============================================================================
print("1. Legacy phone route golden shapes (all 8 routes)")

_reset_switches()

# 1a. GET /phone/v1/screens/apps
r = _CLIENT.get("/phone/v1/screens/apps", headers=_HDR)
d = r.json()
check("legacy screens/apps 200", r.status_code == 200, repr(d))
check("legacy screens/apps top keys exact", set(d.keys()) == {"ok", "apps", "pending_count"}, repr(d.keys()))
check("legacy screens/apps has no connectors key", "connectors" not in d)
by_name = {item["name"]: item for item in d["apps"]}
check("legacy screens/apps lists hello & depper", {"hello", "depper"} <= set(by_name))
hello_item = by_name["hello"]
expected_item_keys = {
    "name", "label", "description", "version", "loaded", "error", "switch",
    "remember", "google", "depends", "depends_met", "missing", "tools",
}
check("legacy screens/apps item keys exact", set(hello_item.keys()) == expected_item_keys, repr(set(hello_item.keys())))
check("legacy screens/apps switch id is app.hello", hello_item["switch"]["id"] == "app.hello", repr(hello_item["switch"]))
depper_item = by_name["depper"]
check("legacy screens/apps depends uses plugin key", depper_item["depends"] == [{"plugin": "hello"}], repr(depper_item["depends"]))
check("legacy screens/apps missing uses plugin word", depper_item["missing"] == ["plugin hello (off)"], repr(depper_item["missing"]))
check("legacy screens/apps depends_met False when hello off", depper_item["depends_met"] is False)

# Turn hello ON via legacy switch id and re-check depper depends_met
toggles.set_switch("app.hello", True, door="app_button")
r2 = _CLIENT.get("/phone/v1/screens/apps", headers=_HDR)
depper_on = {i["name"]: i for i in r2.json()["apps"]}["depper"]
check("legacy screens/apps depends_met True when hello on", depper_on["depends_met"] is True and depper_on["missing"] == [])

# 1b. GET /phone/v1/screens/apps/pending + 1d. POST /phone/v1/settings/apps/confirm
toggles.set_switch("connector.depper", True, door="app_button")
connector_settings.set_unlocked("hello", "hello_mark", True, door="app_button")
connector_settings.set_unlocked("depper", "depper_act", True, door="app_button")

async def _call_mcp(tool_name, args):
    async with Client(rs.app_mcp) as c:
        res = await c.call_tool(tool_name, args)
        return json.loads(res.content[0].text)

act_res = asyncio.run(_call_mcp("hello_mark", {"note": "golden"}))
check("hello_mark returns needs_confirm", act_res.get("status") == "needs_confirm", repr(act_res))
pid = act_res["confirm_id"]

rp = _CLIENT.get("/phone/v1/screens/apps/pending", headers=_HDR)
dp = rp.json()
check("legacy screens/apps/pending 200", rp.status_code == 200)
check("legacy screens/apps/pending top keys exact", set(dp.keys()) == {"ok", "pending"})
p_row = [x for x in dp["pending"] if x["id"] == pid][0]
check(
    "legacy pending item keys exact (app, not connector)",
    set(p_row.keys()) == {"id", "app", "label", "tool", "summary", "created_at", "expires_at"}
    and p_row["app"] == "hello",
    repr(p_row),
)

# Confirm while switched off -> 409 with legacy message "app is switched off or not loaded"
toggles.set_switch("connector.hello", False, door="app_button")
rc_off = _CLIENT.post("/phone/v1/settings/apps/confirm", headers=_HDR, json={"id": pid, "decision": "confirm"})
dc_off = rc_off.json()
check(
    "legacy confirm switched_off 409 exact shape",
    rc_off.status_code == 409
    and dc_off == {"ok": False, "code": "switched_off", "error": "app is switched off or not loaded"},
    repr((rc_off.status_code, dc_off)),
)

# Confirm a depper action while hello (its dependency) is off -> 409 with legacy "plugin hello (off)"
toggles.set_switch("connector.hello", True, door="app_button")
dep_res = asyncio.run(_call_mcp("depper_act", {"label": "wait"}))
dep_pid = dep_res["confirm_id"]
toggles.set_switch("connector.hello", False, door="app_button")
rc_needs = _CLIENT.post("/phone/v1/settings/apps/confirm", headers=_HDR, json={"id": dep_pid, "decision": "confirm"})
dc_needs = rc_needs.json()
check(
    "legacy confirm needs 409 uses plugin word",
    rc_needs.status_code == 409
    and dc_needs.get("code") == "needs"
    and "plugin hello (off)" in dc_needs.get("error", ""),
    repr((rc_needs.status_code, dc_needs)),
)

# Re-enable hello and create fresh pending actions to verify 200 confirm and 200 decline shapes
toggles.set_switch("connector.hello", True, door="app_button")
pid2 = asyncio.run(_call_mcp("hello_mark", {"note": "confirm-me"}))["confirm_id"]
dep_pid2 = asyncio.run(_call_mcp("depper_act", {"label": "decline-me"}))["confirm_id"]
rc_ok = _CLIENT.post("/phone/v1/settings/apps/confirm", headers=_HDR, json={"id": pid2, "decision": "confirm"})
dc_ok = rc_ok.json()
check(
    "legacy confirm 200 shape",
    rc_ok.status_code == 200
    and set(dc_ok.keys()) == {"ok", "state", "result_summary"}
    and dc_ok["ok"] is True
    and dc_ok["state"] == "confirmed",
    repr(dc_ok),
)
rc_dec = _CLIENT.post("/phone/v1/settings/apps/confirm", headers=_HDR, json={"id": dep_pid2, "decision": "decline"})
dc_dec = rc_dec.json()
check(
    "legacy decline 200 shape",
    rc_dec.status_code == 200
    and set(dc_dec.keys()) == {"ok", "state", "result_summary"}
    and dc_dec["ok"] is True
    and dc_dec["state"] == "declined",
    repr(dc_dec),
)

# 1c. POST /phone/v1/settings/apps
rs_rem = _CLIENT.post("/phone/v1/settings/apps", headers=_HDR, json={"app": "hello", "remember": "details"})
ds_rem = rs_rem.json()
check(
    "legacy settings/apps remember 200 exact keys",
    rs_rem.status_code == 200
    and set(ds_rem.keys()) == {"ok", "app", "remember", "changes"}
    and ds_rem["app"] == "hello"
    and ds_rem["remember"] == "details",
    repr(ds_rem),
)

rs_unl = _CLIENT.post("/phone/v1/settings/apps", headers=_HDR, json={"app": "hello", "tool": "hello_mark", "unlocked": True})
ds_unl = rs_unl.json()
check(
    "legacy settings/apps unlock 200 exact keys",
    rs_unl.status_code == 200
    and set(ds_unl.keys()) == {"ok", "app", "tool", "unlocked", "changes"}
    and ds_unl["app"] == "hello"
    and ds_unl["tool"] == "hello_mark"
    and ds_unl["unlocked"] is True,
    repr(ds_unl),
)

rs_404 = _CLIENT.post("/phone/v1/settings/apps", headers=_HDR, json={"app": "ghost", "remember": "note"})
ds_404 = rs_404.json()
check(
    "legacy settings/apps unknown_app 404 exact shape",
    rs_404.status_code == 404
    and ds_404 == {"ok": False, "code": "unknown_app", "error": "no loaded app called ghost"},
    repr((rs_404.status_code, ds_404)),
)

rs_tool = _CLIENT.post("/phone/v1/settings/apps", headers=_HDR, json={"app": "hello", "tool": "hello_nope", "unlocked": True})
ds_tool = rs_tool.json()
check(
    "legacy settings/apps unknown_tool 404 exact shape",
    rs_tool.status_code == 404
    and ds_tool == {"ok": False, "code": "unknown_tool", "error": "app hello has no tool called hello_nope"},
    repr((rs_tool.status_code, ds_tool)),
)

rs_bad = _CLIENT.post("/phone/v1/settings/apps", headers=_HDR, json={"connector": "hello", "remember": "note"})
check(
    "legacy settings/apps rejects connector key with legacy message",
    rs_bad.status_code == 400 and "send app and either" in rs_bad.json().get("error", ""),
    repr(rs_bad.json()),
)

# 1e. POST /phone/v1/settings/apps/taint
rt_ok = _CLIENT.post("/phone/v1/settings/apps/taint", headers=_HDR, json={"source": "notification"})
dt_ok = rt_ok.json()
check(
    "legacy settings/apps/taint 200 exact keys",
    rt_ok.status_code == 200
    and set(dt_ok.keys()) == {"ok", "tainted", "source", "at", "expires_at"}
    and dt_ok["tainted"] is True
    and dt_ok["source"] == "notification",
    repr(dt_ok),
)
rt_bad = _CLIENT.post("/phone/v1/settings/apps/taint", headers=_HDR, json={"source": "bogus"})
check("legacy settings/apps/taint 400 on bad source", rt_bad.status_code == 400 and rt_bad.json()["code"] == "bad_value")
taint.clear()

# 1f. GET /phone/v1/screens/plugin_rules + 1g. POST /phone/v1/settings/plugin_rules + 1h. POST /phone/v1/settings/plugin_rules/suggestion
rr_add = _CLIENT.post("/phone/v1/settings/plugin_rules", headers=_HDR, json={
    "action": "add", "plugin": "hello", "kind": "soft", "text": "Always greet warmly.",
})
dr_add = rr_add.json()
check(
    "legacy settings/plugin_rules add 200 exact keys",
    rr_add.status_code == 200
    and set(dr_add.keys()) == {"ok", "action", "plugin", "rule"}
    and dr_add["plugin"] == "hello"
    and "connector" not in dr_add and "builtin" not in dr_add,
    repr(dr_add),
)
rule_id = dr_add["rule"]["id"]

rr_rivia = _CLIENT.post("/phone/v1/settings/plugin_rules", headers=_HDR, json={
    "action": "add", "plugin": "rivia", "kind": "soft", "text": "Keep general replies concise.",
})
dr_rivia = rr_rivia.json()
check(
    "legacy settings/plugin_rules rivia returns plugin='rivia' (no builtin/connector)",
    rr_rivia.status_code == 200
    and dr_rivia.get("plugin") == "rivia"
    and "connector" not in dr_rivia and "builtin" not in dr_rivia,
    repr(dr_rivia),
)

rr_edit = _CLIENT.post("/phone/v1/settings/plugin_rules", headers=_HDR, json={
    "action": "edit", "plugin": "hello", "id": rule_id, "text": "Greet warmly and briefly.",
})
check("legacy settings/plugin_rules edit 200", rr_edit.status_code == 200 and rr_edit.json().get("plugin") == "hello")

rr_dis = _CLIENT.post("/phone/v1/settings/plugin_rules", headers=_HDR, json={
    "action": "disable", "plugin": "hello", "id": rule_id,
})
check("legacy settings/plugin_rules disable 200", rr_dis.status_code == 200 and rr_dis.json().get("plugin") == "hello")

rr_en = _CLIENT.post("/phone/v1/settings/plugin_rules", headers=_HDR, json={
    "action": "enable", "plugin": "hello", "id": rule_id,
})
check("legacy settings/plugin_rules enable 200", rr_en.status_code == 200 and rr_en.json().get("plugin") == "hello")

rr_404 = _CLIENT.post("/phone/v1/settings/plugin_rules", headers=_HDR, json={
    "action": "add", "plugin": "ghost", "kind": "soft", "text": "Nope.",
})
check(
    "legacy settings/plugin_rules unknown_plugin 404 exact shape",
    rr_404.status_code == 404
    and rr_404.json() == {"ok": False, "code": "unknown_plugin", "error": "unknown plugin 'ghost'"},
    repr((rr_404.status_code, rr_404.json())),
)

# Overview + single + rivia + 404 on GET /phone/v1/screens/plugin_rules
rs_ov = _CLIENT.get("/phone/v1/screens/plugin_rules", headers=_HDR)
ds_ov = rs_ov.json()
check("legacy screens/plugin_rules overview exact top keys", rs_ov.status_code == 200 and set(ds_ov.keys()) == {"ok", "plugins"}, repr(ds_ov))
ov_by_plug = {p["plugin"]: p for p in ds_ov["plugins"]}
check("legacy screens/plugin_rules overview has rivia & hello", {"rivia", "hello"} <= set(ov_by_plug), repr(ov_by_plug.keys()))
check(
    "legacy screens/plugin_rules overview item keys exact",
    set(ov_by_plug["rivia"].keys()) == {"plugin", "hard", "soft", "pending"}
    and set(ov_by_plug["hello"].keys()) == {"plugin", "hard", "soft", "pending"},
    repr(ov_by_plug["rivia"]),
)

rs_one = _CLIENT.get("/phone/v1/screens/plugin_rules?plugin=hello", headers=_HDR)
ds_one = rs_one.json()
check(
    "legacy screens/plugin_rules?plugin=hello exact keys",
    rs_one.status_code == 200
    and set(ds_one.keys()) == {"ok", "plugin", "rules", "suggestions", "log"}
    and ds_one["plugin"] == "hello",
    repr(ds_one.keys()),
)

rs_riv = _CLIENT.get("/phone/v1/screens/plugin_rules?plugin=rivia", headers=_HDR)
ds_riv = rs_riv.json()
check(
    "legacy screens/plugin_rules?plugin=rivia exact keys",
    rs_riv.status_code == 200
    and set(ds_riv.keys()) == {"ok", "plugin", "rules", "suggestions", "log"}
    and ds_riv["plugin"] == "rivia",
    repr(ds_riv.keys()),
)

rs_unk = _CLIENT.get("/phone/v1/screens/plugin_rules?plugin=ghost", headers=_HDR)
check(
    "legacy screens/plugin_rules?plugin=ghost 404 exact shape",
    rs_unk.status_code == 404
    and rs_unk.json() == {"ok": False, "code": "unknown_plugin", "error": "unknown plugin 'ghost'"},
    repr((rs_unk.status_code, rs_unk.json())),
)

# Suggestion accept & decline via POST /phone/v1/settings/plugin_rules/suggestion
sug1 = rules.add_suggestion("hello", "soft", "Offer tea first.", "Jordan likes tea.")
sug2 = rules.add_suggestion("hello", "soft", "Offer coffee second.", "Jordan also likes coffee.")
rs_acc = _CLIENT.post("/phone/v1/settings/plugin_rules/suggestion", headers=_HDR, json={
    "plugin": "hello", "id": sug1["id"], "decision": "accept",
})
ds_acc = rs_acc.json()
check(
    "legacy suggestion accept 200 uses plugin (not connector/builtin)",
    rs_acc.status_code == 200
    and ds_acc.get("plugin") == "hello"
    and ds_acc.get("decision") == "accept"
    and "connector" not in ds_acc and "builtin" not in ds_acc,
    repr(ds_acc),
)
rs_dec = _CLIENT.post("/phone/v1/settings/plugin_rules/suggestion", headers=_HDR, json={
    "plugin": "hello", "id": sug2["id"], "decision": "decline",
})
ds_dec = rs_dec.json()
check(
    "legacy suggestion decline 200 uses plugin",
    rs_dec.status_code == 200 and ds_dec.get("plugin") == "hello" and ds_dec.get("decision") == "decline",
    repr(ds_dec),
)
rs_s404 = _CLIENT.post("/phone/v1/settings/plugin_rules/suggestion", headers=_HDR, json={
    "plugin": "ghost", "id": 1, "decision": "accept",
})
check(
    "legacy suggestion unknown_plugin 404 exact shape",
    rs_s404.status_code == 404
    and rs_s404.json() == {"ok": False, "code": "unknown_plugin", "error": "unknown plugin 'ghost'"},
    repr((rs_s404.status_code, rs_s404.json())),
)

rr_del = _CLIENT.post("/phone/v1/settings/plugin_rules", headers=_HDR, json={
    "action": "delete", "plugin": "hello", "id": rule_id,
})
check(
    "legacy settings/plugin_rules delete 200 exact keys",
    rr_del.status_code == 200
    and set(rr_del.json().keys()) == {"ok", "action", "plugin", "id"}
    and rr_del.json()["plugin"] == "hello",
    repr(rr_del.json()),
)

# =============================================================================
# 2. Switch-ID boundary & both forms accepted
# =============================================================================
print("2. Both switch-id forms accepted; phone screens emit app.<name>")

rt_on = _CLIENT.post("/phone/v1/settings/toggles", headers=_HDR, json={"id": "app.hello", "on": True})
check("POST /settings/toggles accepts app.hello", rt_on.status_code == 200 and rt_on.json().get("ok") is True, repr(rt_on.json()))
check("toggles.runs accepts both app.hello and connector.hello", toggles.runs("app.hello") is True and toggles.runs("connector.hello") is True)

rt_off = _CLIENT.post("/phone/v1/settings/toggles", headers=_HDR, json={"id": "connector.hello", "on": False})
check("POST /settings/toggles accepts connector.hello", rt_off.status_code == 200 and rt_off.json().get("ok") is True, repr(rt_off.json()))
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
# 3. Stored data: read old keys, write only new keys
# =============================================================================
print("3. Stored data migration (read old & new, write only new)")

# 3a. toggles.json: seed app.hello -> read True -> write only connector.* (no app.*)
toggles_path = os.path.join(_RIVIA_DIR, "toggles.json")
with open(toggles_path, "w", encoding="utf-8") as _f:
    json.dump({"version": 1, "choices": {"app.hello": True}}, _f)
check("toggles.json reads legacy app.hello", toggles.runs("connector.hello") is True and toggles.runs("app.hello") is True)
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

# 3b. apps_settings.json: seed top-level "apps" -> read -> write only "connectors"
settings_path = os.path.join(_RIVIA_DIR, compat.SETTINGS_FILE_NAME)
with open(settings_path, "w", encoding="utf-8") as _f:
    json.dump({"version": 1, "apps": {"hello": {"remember": "details", "unlocked": ["hello_mark"]}}}, _f)
check(
    "apps_settings.json reads legacy 'apps' key",
    connector_settings.get_remember("hello") == "details" and connector_settings.is_unlocked("hello", "hello_mark") is True,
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
# 4. Legacy MCP parameter alias & needs_google_permission
# =============================================================================
print("4. Legacy MCP parameter alias & needs_google_permission")

toggles.set_switch("connector.hello", True, door="app_button")
sr_legacy = asyncio.run(_call_mcp("search_rules", {"query": "tea", "plugin": "hello"}))
sr_new = asyncio.run(_call_mcp("search_rules", {"query": "tea", "connector": "hello"}))
check(
    "search_rules MCP accepts legacy plugin= and new connector=",
    sr_legacy.get("ok") is True and sr_new.get("ok") is True
    and len(sr_legacy.get("rules", [])) == len(sr_new.get("rules", [])) >= 1,
    repr((sr_legacy, sr_new)),
)

sg_legacy = asyncio.run(_call_mcp("suggest_rule", {
    "plugin": "hello", "kind": "soft", "text": "Use polite closings.", "why": "Compat test",
}))
check("suggest_rule MCP accepts legacy plugin=", sg_legacy.get("ok") is True and sg_legacy.get("status") == "pending", repr(sg_legacy))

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

print(f"\nResult: {PASS} passed, {FAIL} failed")
sys.exit(0 if FAIL == 0 else 1)
