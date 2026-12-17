#!/usr/bin/env python3
"""Phase-2 phone boundary and tablet connector compatibility tests.

Exercises retired phone routes, canonical switch IDs and permission replies,
stored-key migration, MCP argument aliases, env fallbacks and data folders.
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

# Build an isolated connectors dir containing hello + a dependent connector using legacy depends [{"plugin": "hello"}]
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
import rivia_dream as dream
import rivia_memory as memory
import rivia_routines as routines
import rivia_rules as rules
import rivia_server as rs
import rivia_skillbook as skillbook
import rivia_toggles as toggles

_APP = rs.public_app()
_TOK = ra.mint_door_token("app", 1)["token"]
_HDR = {"Authorization": "Bearer " + _TOK}
_CLIENT = TestClient(_APP)

PASS = 0
FAIL = 0
FAILS = []

def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ok   {name}")
    else:
        FAIL += 1
        FAILS.append(name)
        print(f"  FAIL {name}" + (f" -- {detail}" if detail else ""))


async def _call_mcp(tool_name, args):
    async with Client(rs.app_mcp) as c:
        res = await c.call_tool(tool_name, args)
        return json.loads(res.content[0].text)


# =============================================================================
# 1. Retired routes
# =============================================================================
print("1. Retired phone routes return 404 and are absent from ping")

retired_paths = (
    "/phone/v1/screens/apps",
    "/phone/v1/screens/apps/pending",
    "/phone/v1/settings/apps",
    "/phone/v1/settings/apps/confirm",
    "/phone/v1/settings/apps/taint",
    "/phone/v1/screens/plugin_rules",
    "/phone/v1/settings/plugin_rules",
    "/phone/v1/settings/plugin_rules/suggestion",
)
for path in retired_paths:
    response = (
        _CLIENT.get(path, headers=_HDR)
        if "/screens/" in path
        else _CLIENT.post(path, headers=_HDR, json={})
    )
    check(f"{path} returns 404", response.status_code == 404, response.text)

ping = _CLIENT.get("/phone/v1/ping", headers=_HDR)
check(
    "ping excludes every retired connector route",
    ping.status_code == 200 and set(retired_paths).isdisjoint(ping.json()["routes"]),
    ping.text,
)

# =============================================================================
# 2. Canonical switch IDs at the phone boundary
# =============================================================================
print("2. Phone toggle reads and writes use connector switch IDs")

toggles.set_switch("connector.hello", False, door="app_button")
result = _CLIENT.post("/phone/v1/settings/toggles", headers=_HDR, json={"id": "app.hello", "on": True})
check(
    "old ID returns the normal unknown_id error and leaves hello off",
    result.status_code == 400
    and result.json() == {"ok": False, "code": "unknown_id", "error": "there's no piece called app.hello"}
    and toggles.runs("connector.hello") is False,
    result.text,
)

result = _CLIENT.post("/phone/v1/settings/toggles", headers=_HDR, json={"id": "connector.hello", "on": True})
for label, response in (
    ("settings/toggles", result),
    ("screens/toggles", _CLIENT.get("/phone/v1/screens/toggles", headers=_HDR)),
):
    pieces = {piece["id"]: piece for piece in response.json().get("pieces", [])}
    hello = pieces.get("connector.hello", {})
    check(
        f"{label} shows the enabled connector ID and title",
        response.status_code == 200
        and hello.get("value") is True
        and hello.get("title") == "Hello connector"
        and not any(sid.startswith("app.") for sid in pieces),
        repr(hello),
    )

os.environ["RIVIA_CONNECTORS"] = "0"
try:
    result = _CLIENT.post("/phone/v1/settings/toggles", headers=_HDR, json={"id": "connector.depper", "on": True})
    check(
        "toggle env_off error names RIVIA_CONNECTORS",
        result.status_code == 409 and result.json() == {
            "ok": False, "code": "env_off", "error": "Off by env flag RIVIA_CONNECTORS; needs a restart",
        },
        result.text,
    )
finally:
    os.environ["RIVIA_CONNECTORS"] = "1"

# =============================================================================
# 3. Stored data: read old keys, write only new keys; *_edits.jsonl untouched
# =============================================================================
print("3. Stored data migration (read old & new, write only new, *_edits.jsonl history preserved)")

# 3a. toggles.json + toggles_edits.jsonl: seed legacy history, read & migrate, check history untouched
check("manifest reads legacy plugin dependencies as connectors",
      connectors.connector_depends("depper") == [{"connector": "hello"}])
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
toggles.set_switch("connector.depper", True, door="app_button")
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
rules.add_rule("hello", "soft", "Offer tea with breakfast.", by="app_button")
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

# needs_google_permission exposes the connector name.
with open(os.environ["RIVIA_GOOGLE_TOKEN_PATH"], "w", encoding="utf-8") as _f:
    json.dump({
        "access_token": "ya29.fake-test-token",
        "refresh_token": "1//fake-refresh-token",
        "expires_at": 4102444800,
        "scope": "https://www.googleapis.com/auth/drive.file",
    }, _f)
gp_res = asyncio.run(_call_mcp("hello_cloud", {"item": "greeting"}))
check(
    "needs_google_permission uses the canonical connector field",
    gp_res.get("status") == "needs_google_permission"
    and "app" not in gp_res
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
