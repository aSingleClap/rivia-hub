"""Builder P1 (connector dependencies): manifest 'depends' validation, plain-code dependency checks,
cycle detection, hiding tools/skills/routines when unmet without changing switches or settings,
Gate 1 catalog/blueprint integration, GET /phone/v1/screens/connectors and Hub parts.connectors surfaces,
and real connectors (calendar, gmail, maps) unchanged.

Uses neutral made-up connectors, skills and routines in a throwaway temp folder.
Never touches ~/rivia, ~/.rivia or live code.
    python test_connector_depends.py
"""
import asyncio
import copy
import hashlib
import http.client as http_client
import json
import os
import secrets
import shutil
import socket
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

CONNECTORS_DIR = os.path.join(TMP, "connectors")
SKILLS_DIR = os.path.join(TMP, "skills")
ROUTINES_DIR = os.path.join(TMP, "routines")
os.makedirs(CONNECTORS_DIR, exist_ok=True)
os.makedirs(SKILLS_DIR, exist_ok=True)
os.makedirs(ROUTINES_DIR, exist_ok=True)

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
    RIVIA_ROUTINES="0",
    RIVIA_GOOGLE_TOKEN_PATH=os.path.join(DOT, "google_token.json"),
    RIVIA_CONNECTORS_DIR=CONNECTORS_DIR,
    RIVIA_SKILLS_DIR=SKILLS_DIR,
    RIVIA_ROUTINES_DIR=ROUTINES_DIR,
    RIVIA_EMBED_MODEL=os.path.join(TMP, "no-model.gguf"),
)
for _k in ("RIVIA_CONNECTORS", "RIVIA_APPS", "RIVIA_APPS_DIR"):
    os.environ.pop(_k, None)

import uvicorn  # noqa: E402
from fastmcp import Client  # noqa: E402

import rivia_connectors as connectors  # noqa: E402
import rivia_connector_settings as connector_settings  # noqa: E402
import rivia_auth as ra  # noqa: E402
import rivia_builder as builder  # noqa: E402
import rivia_registry as reg  # noqa: E402
import rivia_routines as routines  # noqa: E402
import rivia_server as rs  # noqa: E402
import rivia_skillbook as skillbook  # noqa: E402
import rivia_toggles as toggles  # noqa: E402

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


def expect_value_error(fn, label, substr=None):
    try:
        fn()
    except ValueError as e:
        if substr is None or substr.lower() in str(e).lower():
            ok(True, "%s (%s)" % (label, str(e)))
        else:
            ok(False, "%s (expected %r in %r)" % (label, substr, str(e)))
        return
    ok(False, "%s (did not raise ValueError)" % label)


def file_sha256(path):
    if not os.path.isfile(path):
        return None
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def http_get(base, path, token):
    u = urllib.parse.urlsplit(base)
    conn = http_client.HTTPConnection(u.hostname, u.port, timeout=10)
    try:
        conn.request("GET", path, headers={"authorization": "Bearer " + token})
        resp = conn.getresponse()
        body = resp.read().decode("utf-8")
        return resp.status, json.loads(body)
    finally:
        conn.close()


def make_connector(root, name, *, depends=None, include_act=False, marker_env=None):
    folder = os.path.join(root, name)
    os.makedirs(folder, exist_ok=True)
    mod_file = "%s_mod.py" % name
    lines = []
    if marker_env:
        # (a connector may no longer import os, so the canary goes through the kit: if this module ever ran,
        # open_db would create the connector's data folder, checked below)
        lines.append("import rivia_appkit as kit")
        lines.append("kit.open_db(%r)" % name)
    lines.extend([
        "def read_val(tag='ok'):",
        "    return {'ok': True, 'connector': %r, 'tag': tag}" % name,
    ])
    tools = [{
        "name": "%s_read" % name,
        "fn": "read_val",
        "kind": "reads",
        "time_budget_s": 5,
        "description": "Read-only sample tool for %s." % name,
        "summary": "read %s value" % name,
    }]
    if include_act:
        lines.extend([
            "def act_val(item='x'):",
            "    return {'ok': True, 'connector': %r, 'changed': item}" % name,
            "def act_val_summary(item='x'):",
            "    return 'change %s item ' + str(item)" % name,
        ])
        tools.append({
            "name": "%s_act" % name,
            "fn": "act_val",
            "summary_fn": "act_val_summary",
            "kind": "acts",
            "time_budget_s": 5,
            "description": "Acting sample tool for %s." % name,
            "summary": "change %s item" % name,
        })
    with open(os.path.join(folder, mod_file), "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    manifest = {
        "name": name,
        "label": name.replace("_", " ").title(),
        "version": "1.0.0",
        "description": "Neutral test connector %s." % name,
        "switch_title": "%s connector" % name,
        "module": mod_file,
        "remember_default": "none",
        "google_scopes": [],
        "tools": tools,
    }
    if depends is not None:
        manifest["depends"] = depends
    with open(os.path.join(folder, "manifest.json"), "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, indent=2)
    return folder, manifest


def make_skill(root, name, *, connector=None, uses_tools=None):
    folder = os.path.join(root, name)
    os.makedirs(folder, exist_ok=True)
    meta = {
        "name": name,
        "label": name.replace("_", " ").title(),
        "summary": "Neutral instructions for %s." % name,
        "version": "1.0.0",
        "connector": connector,
        "uses_tools": list(uses_tools or []),
        "author": "claude-code",
    }
    with open(os.path.join(folder, "skill.json"), "w", encoding="utf-8") as fh:
        json.dump(meta, fh, indent=2)
    with open(os.path.join(folder, "skill.md"), "w", encoding="utf-8") as fh:
        fh.write("Follow the neutral steps for %s.\n" % name)
    return folder


def make_routine(root, name, *, connector=None, tool_name="check_myself", daily_at="09:00"):
    folder = os.path.join(root, name)
    os.makedirs(folder, exist_ok=True)
    meta = {
        "name": name,
        "label": name.replace("_", " ").title(),
        "summary": "Neutral check for %s." % name,
        "version": "1.0.0",
        "author": "claude-code",
        "connector": connector,
        "runs": {"type": "tool", "tool": tool_name, "args": {}},
        "schedule": {"daily_at": daily_at},
    }
    with open(os.path.join(folder, "routine.json"), "w", encoding="utf-8") as fh:
        json.dump(meta, fh, indent=2)
    return folder


# =============================================================================
print("1. Manifest schema validation for optional 'depends'")
# =============================================================================
schema_dir = os.path.join(TMP, "schema_connectors")
os.makedirs(schema_dir, exist_ok=True)
base_folder, base_manifest = make_connector(schema_dir, "shape_conn")

norm_none = connectors.validate_manifest(base_manifest, base_folder)
ok(norm_none["depends"] == [], "omitted 'depends' normalizes to []")

m_valid = copy.deepcopy(base_manifest)
m_valid["depends"] = [
    {"connector": "alpha"},
    {"tool": "alpha_read"},
    {"skill": "guide_one"},
    {"routine": "job_one"},
    {"connector": "alpha"},  # duplicate deduplicated
]
norm_ok = connectors.validate_manifest(m_valid, base_folder)
ok(norm_ok["depends"] == [
    {"connector": "alpha"},
    {"tool": "alpha_read"},
    {"skill": "guide_one"},
    {"routine": "job_one"},
], "valid 'depends' of all 4 kinds accepted and deduplicated: %s" % norm_ok["depends"])

m_20 = copy.deepcopy(base_manifest)
m_20["depends"] = [{"connector": "c_%d" % i} for i in range(20)]
ok(len(connectors.validate_manifest(m_20, base_folder)["depends"]) == 20, "20 depends items accepted (max)")

for label, bad_val, substr in (
    ("depends not a list (dict)", {"connector": "alpha"}, "must be a list"),
    ("depends not a list (str)", "alpha", "must be a list"),
    ("depends null", None, "must be a list"),
    ("depends > 20 items", [{"connector": "c_%d" % i} for i in range(21)], "at most 20"),
    ("depends item not an object", ["alpha"], "JSON object"),
    ("depends item unknown key", [{"widget": "alpha"}], "unknown key"),
    ("depends item extra key beside connector", [{"connector": "alpha", "extra": "x"}], "unknown key"),
    ("depends item empty object", [{}], "exactly one"),
    ("depends item two valid keys", [{"connector": "alpha", "tool": "alpha_read"}], "exactly one"),
    ("depends item empty name", [{"connector": ""}], "1-64"),
    ("depends item non-string name", [{"tool": 123}], "1-64"),
    ("depends item uppercase/space name", [{"skill": "Bad Name"}], "1-64"),
    ("depends item slash in name", [{"routine": "a/b"}], "1-64"),
):
    m_bad = copy.deepcopy(base_manifest)
    m_bad["depends"] = bad_val
    expect_value_error(lambda m=m_bad: connectors.validate_manifest(m, base_folder), label, substr)


# =============================================================================
print("2. Met / unmet for each kind (connector, tool, skill, routine) + transitive")
# =============================================================================
# Build neutral connectors in CONNECTORS_DIR:
#   - alpha: no depends, has read + act tool
#   - beta: depends on connector alpha
#   - gamma: depends on connector beta (transitive: gamma -> beta -> alpha)
#   - dep_tool_read: depends on tool alpha_read
#   - dep_tool_act: depends on tool alpha_act (must be unlocked too)
#   - dep_tool_builtin: depends on built-in check_myself
#   - dep_guide: depends on skill guide_one
#   - dep_routine: depends on routine job_one
#   - dep_missing: depends on nonexistent connector/tool/skill/routine
make_connector(CONNECTORS_DIR, "alpha", include_act=True)
make_connector(CONNECTORS_DIR, "beta", depends=[{"connector": "alpha"}], include_act=True)
make_connector(CONNECTORS_DIR, "gamma", depends=[{"connector": "beta"}])
make_connector(CONNECTORS_DIR, "dep_tool_read", depends=[{"tool": "alpha_read"}])
make_connector(CONNECTORS_DIR, "dep_tool_act", depends=[{"tool": "alpha_act"}])
make_connector(CONNECTORS_DIR, "dep_tool_builtin", depends=[{"tool": "check_myself"}])
make_connector(CONNECTORS_DIR, "dep_guide", depends=[{"skill": "guide_one"}])
make_connector(CONNECTORS_DIR, "dep_routine", depends=[{"routine": "job_one"}])
make_connector(CONNECTORS_DIR, "dep_missing", depends=[
    {"connector": "ghost_conn"},
    {"tool": "ghost_tool"},
    {"skill": "ghost_skill"},
    {"routine": "ghost_routine"},
])

# Neutral skills and routines:
#   - guide_one: standalone skill (used as dependency by dep_skill)
#   - guide_beta: skill belonging to connector beta (hidden when beta's deps are unmet)
#   - job_one: standalone routine running check_myself (used as dependency by dep_routine)
#   - job_beta: routine belonging to connector beta running beta_read (paused when beta's deps are unmet)
make_skill(SKILLS_DIR, "guide_one", connector=None, uses_tools=["check_myself"])
make_skill(SKILLS_DIR, "guide_beta", connector="beta", uses_tools=["beta_read"])
make_routine(ROUTINES_DIR, "job_one", connector=None, tool_name="check_myself", daily_at="09:00")
make_routine(ROUTINES_DIR, "job_beta", connector="beta", tool_name="beta_read", daily_at="09:00")

# Start real server to verify MCP /rivia/v1/mcp, /hub/v1/mcp, and HTTP GET /phone/v1/screens/connectors
with socket.socket() as s:
    s.bind(("127.0.0.1", 0))
    PORT = s.getsockname()[1]

server = uvicorn.Server(uvicorn.Config(rs.public_app(), host="127.0.0.1", port=PORT, log_level="warning"))
threading.Thread(target=server.run, daemon=True).start()
for _ in range(200):
    if server.started:
        break
    time.sleep(0.05)
ok(server.started, "test server started cleanly with all neutral dependency connectors")

BASE = "http://127.0.0.1:%d" % PORT
APP_TOK = ra.mint_door_token("app", 1)["token"]
ADMIN_TOK = ra.mint_door_token("admin", 1)["token"]

# Initially all connector/skill/routine switches are OFF.
ok(all(a["ok"] is True for a in connectors.loaded()), "every neutral test connector loaded cleanly: %s" % [(a["name"], a["error"]) for a in connectors.loaded() if not a["ok"]])
ok(connectors.depends_met("alpha") is True, "alpha (no depends) has depends_met=True")
ok(connectors.depends_met("dep_tool_builtin") is True, "dep_tool_builtin (built-in check_myself) has depends_met=True")
ok(connectors.depends_met("beta") is False, "beta unmet while alpha is OFF")
ok(connectors.depends_met("gamma") is False, "gamma unmet while beta/alpha are OFF")
ok(connectors.depends_met("dep_tool_read") is False, "dep_tool_read unmet while alpha is OFF")
ok(connectors.depends_met("dep_tool_act") is False, "dep_tool_act unmet while alpha is OFF and locked")
ok(connectors.depends_met("dep_guide") is False, "dep_guide unmet while guide_one is OFF")
ok(connectors.depends_met("dep_routine") is False, "dep_routine unmet while job_one is OFF")
dm_ok, dm_miss = connectors.depends_status("dep_missing")
ok(dm_ok is False and len(dm_miss) == 4
   and any("ghost_conn" in m for m in dm_miss)
   and any("ghost_tool" in m for m in dm_miss)
   and any("ghost_skill" in m for m in dm_miss)
   and any("ghost_routine" in m for m in dm_miss),
   "dep_missing reports all 4 nonexistent dependency kinds: %s" % dm_miss)

# Turn ON beta, gamma, dep_tool_read, dep_tool_act, dep_guide, dep_routine, guide_beta, job_beta
# while keeping alpha, guide_one, job_one OFF!
for sw_id in (
    "connector.beta", "connector.gamma", "connector.dep_tool_read", "connector.dep_tool_act",
    "connector.dep_guide", "connector.dep_routine", "skill.guide_beta", "routine.job_beta",
):
    toggles.set_switch(sw_id, True, door="app_button", note="enable for unmet test")

# Unlock beta_act too so we verify unlock state survives unmet -> met without changing settings file
connector_settings.set_unlocked("beta", "beta_act", True, door="app_button", note="unlock beta_act")
connector_settings.set_remember("beta", "note", door="app_button", note="remember note")

toggles_hash_unmet = file_sha256(toggles.path())
settings_hash_unmet = file_sha256(connector_settings.path())

# =============================================================================
print("3. Unmet effect: tools hidden & refused with 'needs', skills hidden, routines don't run, Gate 1")
# =============================================================================
async def check_unmet_mcp():
    async with Client(BASE + "/rivia/v1/mcp", auth=APP_TOK) as c:
        names = {t.name for t in await c.list_tools()}
        for hidden_tool in (
            "beta_read", "beta_act", "gamma_read",
            "dep_tool_read_read", "dep_tool_act_read", "dep_guide_read", "dep_routine_read",
        ):
            ok(hidden_tool not in names, "unmet tool %s is NOT listed on Rivia's door" % hidden_tool)

        # Calling an unmet tool via MCP returns {"ok": False, "code": "needs", "say": "<connector> needs <what>"}
        r_beta = (await c.call_tool("beta_read", {"tag": "hi"}, raise_on_error=False)).structured_content or {}
        ok(r_beta.get("ok") is False and r_beta.get("code") == "needs"
           and isinstance(r_beta.get("say"), str)
           and r_beta["say"].startswith("beta needs ")
           and "alpha" in r_beta["say"],
           "MCP call to unmet beta_read refused with code='needs': %s" % r_beta)

        r_act = (await c.call_tool("beta_act", {"item": "z"}, raise_on_error=False)).structured_content or {}
        ok(r_act.get("ok") is False and r_act.get("code") == "needs"
           and "alpha" in (r_act.get("say") or ""),
           "MCP call to unmet acting tool beta_act refused with code='needs' (not 'locked'): %s" % r_act)

        r_sk = (await c.call_tool("dep_guide_read", {}, raise_on_error=False)).structured_content or {}
        ok(r_sk.get("ok") is False and r_sk.get("code") == "needs"
           and "guide_one" in (r_sk.get("say") or ""),
           "MCP call to unmet dep_guide_read refused with code='needs': %s" % r_sk)

        r_rt = (await c.call_tool("dep_routine_read", {}, raise_on_error=False)).structured_content or {}
        ok(r_rt.get("ok") is False and r_rt.get("code") == "needs"
           and "job_one" in (r_rt.get("say") or ""),
           "MCP call to unmet dep_routine_read refused with code='needs': %s" % r_rt)

        # Skill belonging to beta is hidden while beta's dependencies are unmet
        ms = (await c.call_tool("my_skills", {}, raise_on_error=False)).data or []
        rs_beta = (await c.call_tool("read_skill", {"name": "guide_beta"}, raise_on_error=False)).structured_content or {}
        ok("guide_beta" not in [s["name"] for s in ms], "guide_beta hidden from my_skills while beta deps unmet")
        ok(rs_beta == skillbook.NOT_AVAILABLE_REPLY,
           "read_skill refuses guide_beta while beta deps unmet: %s" % rs_beta)

asyncio.run(check_unmet_mcp())

# Direct call_tool_guarded check too
guarded_beta = reg.call_tool_guarded("beta_read", {"tag": "direct"})
ok(guarded_beta.get("ok") is False and guarded_beta.get("code") == "needs"
   and "alpha" in (guarded_beta.get("say") or ""),
   "call_tool_guarded returns code='needs' for unmet connector tool: %s" % guarded_beta)

# Routine belonging to beta does NOT run on due tick while beta's deps are unmet
routines.reset_tick_state()
due_ts = datetime(2026, 12, 14, 9, 0, 10, tzinfo=TZ).timestamp()
ev_unmet = routines.tick(now=due_ts)
ok(ev_unmet == [] and not os.path.exists(routines.db_path()),
   "job_beta does NOT run (and does not create routines.db) while beta deps are unmet: %s" % ev_unmet)

# Gate 1 in core/rivia_builder.py treats beta's tools as NOT granted with the reason
cat_unmet = builder.build_catalog()
ok(cat_unmet["beta.beta_read"]["granted"] is False
   and "unmet_depends" in cat_unmet["beta.beta_read"]["failed"]
   and "beta needs" in cat_unmet["beta.beta_read"]["reason"]
   and "alpha" in cat_unmet["beta.beta_read"]["reason"],
   "build_catalog marks beta.beta_read not granted with unmet_depends reason: %s" % cat_unmet["beta.beta_read"]["reason"])

g1_unmet = builder.run_gate1({
    "goal": "Use beta_read for a neutral check.",
    "pieces": [{"type": "tool", "name": "beta_read", "status": "existing", "what": "read beta"}],
    "reads": ["beta.beta_read"],
    "changes": [],
}, catalog=cat_unmet)
ok(g1_unmet["ok"] is False
   and any("beta needs" in p and "alpha" in p for p in g1_unmet["problems"]),
   "Gate 1 blocks blueprint needing beta.beta_read with unmet reason: %s" % g1_unmet["problems"])

# No switch or setting was changed by any of the unmet checks
ok(file_sha256(toggles.path()) == toggles_hash_unmet, "toggles.json unchanged while dependencies are unmet")
ok(file_sha256(connector_settings.path()) == settings_hash_unmet, "connector settings file unchanged while dependencies are unmet")
ok(toggles.runs("connector.beta") and toggles.runs("skill.guide_beta") and toggles.runs("routine.job_beta"),
   "connector.beta, skill.guide_beta, routine.job_beta switches remain ON (nothing turned off)")

# =============================================================================
print("4. Screens & Hub surfaces while dependencies are unmet")
# =============================================================================
st_code, screen_unmet = http_get(BASE, "/phone/v1/screens/connectors", APP_TOK)
ok(st_code == 200 and screen_unmet.get("ok") is True, "GET /phone/v1/screens/connectors returns 200 ok")
scr_by = {a["name"]: a for a in screen_unmet["connectors"]}
ok(scr_by["beta"]["depends"] == [{"connector": "alpha"}]
   and scr_by["beta"]["depends_met"] is False
   and len(scr_by["beta"]["missing"]) == 1
   and "alpha" in scr_by["beta"]["missing"][0],
   "screens/connectors reports beta depends, depends_met=False, missing: %s" % scr_by["beta"]["missing"])
ok(scr_by["gamma"]["depends"] == [{"connector": "beta"}]
   and scr_by["gamma"]["depends_met"] is False
   and any("beta" in m for m in scr_by["gamma"]["missing"]),
   "screens/connectors reports gamma transitive unmet dependency on beta: %s" % scr_by["gamma"]["missing"])
ok(scr_by["alpha"]["depends"] == [] and scr_by["alpha"]["depends_met"] is True and scr_by["alpha"]["missing"] == [],
   "screens/connectors reports alpha depends=[], depends_met=True, missing=[]")


async def get_hub_connectors():
    async with Client(BASE + "/hub/v1/mcp", auth=ADMIN_TOK) as hc:
        st = (await hc.call_tool("status", {}, raise_on_error=False)).structured_content or {}
    return {a["name"]: a for a in (st.get("parts") or {}).get("connectors") or []}


hub_unmet = asyncio.run(get_hub_connectors())
ok(hub_unmet["beta"]["depends"] == [{"connector": "alpha"}]
   and hub_unmet["beta"]["depends_met"] is False
   and hub_unmet["beta"]["missing"] == scr_by["beta"]["missing"],
   "Hub status parts.connectors matches screens/connectors depends/depends_met/missing for beta: %s" % hub_unmet["beta"])

hub_html = os.path.join(str(_paths.REPO), "public", "index.html")
if os.path.isfile(hub_html):
    html_src = open(hub_html, encoding="utf-8").read()
    ok("depends_met === false" in html_src and "'needs: '" in html_src,
       "public/index.html renderStatusConnectors renders 'needs: <missing>' when depends_met is false")


# =============================================================================
print("5. Dependencies met again -> everything comes back with NO setting change on dependents")
# =============================================================================
# Turn alpha ON -> beta, gamma, dep_tool_read become met! (dep_tool_act still waits on alpha_act unlock)
toggles.set_switch("connector.alpha", True, door="app_button", note="turn on base connector")
ok(connectors.depends_met("beta") is True, "beta becomes met once connector.alpha is ON")
ok(connectors.depends_met("gamma") is True, "gamma (transitive) becomes met once connector.alpha is ON")
ok(connectors.depends_met("dep_tool_read") is True, "dep_tool_read becomes met once connector.alpha is ON")
ok(connectors.depends_met("dep_tool_act") is False
   and any("locked" in m for m in connectors.depends_status("dep_tool_act")[1]),
   "dep_tool_act stays unmet while alpha_act is still locked: %s" % connectors.depends_status("dep_tool_act")[1])

# Unlock alpha_act -> dep_tool_act becomes met!
connector_settings.set_unlocked("alpha", "alpha_act", True, door="app_button", note="unlock alpha_act")
ok(connectors.depends_met("dep_tool_act") is True, "dep_tool_act becomes met once alpha_act is unlocked")

# Turn guide_one ON -> dep_guide becomes met!
toggles.set_switch("skill.guide_one", True, door="app_button", note="turn on guide_one")
ok(connectors.depends_met("dep_guide") is True, "dep_guide becomes met once skill.guide_one is ON")

# Turn job_one ON -> dep_routine becomes met!
toggles.set_switch("routine.job_one", True, door="app_button", note="turn on job_one")
ok(connectors.depends_met("dep_routine") is True, "dep_routine becomes met once routine.job_one is ON")

# Verify beta's own remember & unlock settings were never altered
ok(connector_settings.get_remember("beta", default="none") == "note"
   and connector_settings.is_unlocked("beta", "beta_act") is True,
   "beta's remember and unlock settings remained untouched across unmet -> met")


async def check_met_mcp():
    async with Client(BASE + "/rivia/v1/mcp", auth=APP_TOK) as c:
        names = {t.name for t in await c.list_tools()}
        for live_tool in (
            "beta_read", "beta_act", "gamma_read",
            "dep_tool_read_read", "dep_tool_act_read", "dep_guide_read", "dep_routine_read",
        ):
            ok(live_tool in names, "met tool %s is now listed on Rivia's door" % live_tool)

        r_beta = (await c.call_tool("beta_read", {"tag": "back"}, raise_on_error=False)).structured_content or {}
        ok(r_beta == {"ok": True, "connector": "beta", "tag": "back"},
           "MCP call to beta_read succeeds once dependency is met: %s" % r_beta)

        ms = (await c.call_tool("my_skills", {}, raise_on_error=False)).data or []
        rs_beta = (await c.call_tool("read_skill", {"name": "guide_beta"}, raise_on_error=False)).structured_content or {}
        ok("guide_beta" in [s["name"] for s in ms] and rs_beta.get("ok") is True,
           "guide_beta skill is visible and readable again once beta deps are met")

asyncio.run(check_met_mcp())

# Pending confirmation guard: queue beta_act while met, then turn alpha OFF before confirming -> 409 code='needs'
beta_confirm = reg.call_tool_guarded("beta_act", {"item": "pending_one"})
ok(beta_confirm.get("ok") is True and beta_confirm.get("status") == "needs_confirm",
   "beta_act queues confirmation while met: %s" % beta_confirm)
toggles.set_switch("connector.alpha", False, door="app_button", note="drop dep before confirm")
c_status, c_body = connectors.decide_pending(beta_confirm["confirm_id"], "confirm", door="app_button")
ok(c_status == 409 and c_body.get("code") == "needs" and "alpha" in (c_body.get("error") or ""),
   "confirming pending acting tool after dep drops returns 409 code='needs': %s %s" % (c_status, c_body))
toggles.set_switch("connector.alpha", True, door="app_button", note="restore alpha")

# Routine job_beta now runs on due tick and writes a note!
routines.reset_tick_state()
due_ts_2 = datetime(2026, 12, 15, 9, 0, 5, tzinfo=TZ).timestamp()
ev_met = routines.tick(now=due_ts_2)
ok(any(e["name"] == "job_beta" and e["status"] == "ok" for e in ev_met),
   "job_beta runs on due tick once beta's dependencies are met: %s" % ev_met)

# Gate 1 now marks beta.beta_read granted!
cat_met = builder.build_catalog()
ok(cat_met["beta.beta_read"]["granted"] is True and cat_met["beta.beta_read"]["failed"] == [],
   "build_catalog marks beta.beta_read granted once dependency is met")
g1_met = builder.run_gate1({
    "goal": "Use beta_read for a neutral check.",
    "pieces": [{"type": "tool", "name": "beta_read", "status": "existing", "what": "read beta"}],
    "reads": ["beta.beta_read"],
    "changes": [],
}, catalog=cat_met)
ok(g1_met["ok"] is True and g1_met["problems"] == [],
   "Gate 1 passes once beta's dependency is met: %s" % g1_met)

# Screens and Hub now report depends_met=True, missing=[]
st_code2, screen_met = http_get(BASE, "/phone/v1/screens/connectors", APP_TOK)
scr_by2 = {a["name"]: a for a in screen_met["connectors"]}
hub_met = asyncio.run(get_hub_connectors())
ok(st_code2 == 200 and scr_by2["beta"]["depends_met"] is True and scr_by2["beta"]["missing"] == []
   and hub_met["beta"]["depends_met"] is True and hub_met["beta"]["missing"] == [],
   "screens/connectors and Hub status report beta depends_met=True, missing=[] once met")

server.should_exit = True


# =============================================================================
print("6. Cycle detection (2-cycle, self-cycle, 3-cycle, indirect tool cycle, non-cyclic diamond)")
# =============================================================================
cyc_dir = os.path.join(TMP, "cycle_connectors")
os.makedirs(cyc_dir, exist_ok=True)
os.environ.pop("RIVIA_TEST_CYC_A_RAN", None)
os.environ.pop("RIVIA_TEST_CYC_B_RAN", None)

# 2-cycle: cyc_a <-> cyc_b; plus watcher -> cyc_a (not on cycle)
make_connector(cyc_dir, "cyc_a", depends=[{"connector": "cyc_b"}], marker_env="RIVIA_TEST_CYC_A_RAN")
make_connector(cyc_dir, "cyc_b", depends=[{"connector": "cyc_a"}], marker_env="RIVIA_TEST_CYC_B_RAN")
make_connector(cyc_dir, "watcher", depends=[{"connector": "cyc_a"}])
# Self-cycle: self_cyc -> self_cyc
make_connector(cyc_dir, "self_cyc", depends=[{"connector": "self_cyc"}])
# 3-cycle: tri_a -> tri_b -> tri_c -> tri_a
make_connector(cyc_dir, "tri_a", depends=[{"connector": "tri_b"}])
make_connector(cyc_dir, "tri_b", depends=[{"connector": "tri_c"}])
make_connector(cyc_dir, "tri_c", depends=[{"connector": "tri_a"}])
# Indirect cycle via tool: ind_a depends on tool ind_b_read; ind_b depends on connector ind_a
make_connector(cyc_dir, "ind_a", depends=[{"tool": "ind_b_read"}])
make_connector(cyc_dir, "ind_b", depends=[{"connector": "ind_a"}])
# Non-cyclic diamond: dm_top -> dm_left, dm_right -> dm_base
make_connector(cyc_dir, "dm_base")
make_connector(cyc_dir, "dm_left", depends=[{"connector": "dm_base"}])
make_connector(cyc_dir, "dm_right", depends=[{"connector": "dm_base"}])
make_connector(cyc_dir, "dm_top", depends=[{"connector": "dm_left"}, {"connector": "dm_right"}])

os.environ["RIVIA_CONNECTORS_DIR"] = cyc_dir
cyc_loaded = {a["name"]: a for a in connectors.load_all()}

ok(cyc_loaded["cyc_a"]["ok"] is False
   and cyc_loaded["cyc_a"]["error"] == "dependency cycle: cyc_a -> cyc_b -> cyc_a"
   and cyc_loaded["cyc_a"]["depends_met"] is False
   and cyc_loaded["cyc_a"]["missing"] == ["dependency cycle: cyc_a -> cyc_b -> cyc_a"],
   "cyc_a refused with exact cycle reason: %s" % cyc_loaded["cyc_a"]["error"])
ok(cyc_loaded["cyc_b"]["ok"] is False
   and cyc_loaded["cyc_b"]["error"] == "dependency cycle: cyc_b -> cyc_a -> cyc_b",
   "cyc_b refused with exact cycle reason: %s" % cyc_loaded["cyc_b"]["error"])
ok(not os.path.exists(os.path.join(RIVIA_DIR, "connectors", "cyc_a"))
   and not os.path.exists(os.path.join(RIVIA_DIR, "connectors", "cyc_b")),
   "cyclic connector module code is NEVER executed")
ok("connector.cyc_a" not in toggles.BY_ID and "connector.cyc_b" not in toggles.BY_ID
   and reg.entry_by_name("cyc_a_read") is None and reg.entry_by_name("cyc_b_read") is None,
   "cyclic connectors register neither switches nor tools")

ok(cyc_loaded["watcher"]["ok"] is True and cyc_loaded["watcher"]["depends_met"] is False
   and any("cyc_a" in m for m in cyc_loaded["watcher"]["missing"]),
   "non-cyclic connector depending on a cyclic connector still loads and reports it missing: %s" % cyc_loaded["watcher"]["missing"])

ok(cyc_loaded["self_cyc"]["ok"] is False
   and cyc_loaded["self_cyc"]["error"] == "dependency cycle: self_cyc -> self_cyc",
   "self-cycle refused: %s" % cyc_loaded["self_cyc"]["error"])

ok(cyc_loaded["tri_a"]["ok"] is False
   and cyc_loaded["tri_a"]["error"] == "dependency cycle: tri_a -> tri_b -> tri_c -> tri_a",
   "3-node cycle refused: %s" % cyc_loaded["tri_a"]["error"])

ok(cyc_loaded["ind_a"]["ok"] is False
   and cyc_loaded["ind_a"]["error"] == "dependency cycle: ind_a -> ind_b -> ind_a"
   and cyc_loaded["ind_b"]["ok"] is False
   and cyc_loaded["ind_b"]["error"] == "dependency cycle: ind_b -> ind_a -> ind_b",
   "indirect tool cycle refused: %s / %s" % (cyc_loaded["ind_a"]["error"], cyc_loaded["ind_b"]["error"]))

for dn in ("dm_base", "dm_left", "dm_right", "dm_top"):
    ok(cyc_loaded[dn]["ok"] is True, "non-cyclic diamond connector %s loads cleanly" % dn)

# Screen view also exposes cyclic connector error & missing cleanly
cyc_scr = {a["name"]: a for a in connectors.screen_view()["connectors"]}
ok(cyc_scr["cyc_a"]["loaded"] is False
   and cyc_scr["cyc_a"]["depends"] == [{"connector": "cyc_b"}]
   and cyc_scr["cyc_a"]["depends_met"] is False
   and cyc_scr["cyc_a"]["missing"] == ["dependency cycle: cyc_a -> cyc_b -> cyc_a"],
   "screen_view reports cyclic connector depends, depends_met=False, missing")


# =============================================================================
print("7. Real existing connectors (calendar, gmail, maps) are unchanged and report depends_met=True")
# =============================================================================
real_connectors_dir = os.path.join(str(_paths.CODE), "connectors")
os.environ["RIVIA_CONNECTORS_DIR"] = real_connectors_dir
os.environ.pop("RIVIA_SKILLS_DIR", None)
os.environ.pop("RIVIA_ROUTINES_DIR", None)
real_loaded = {a["name"]: a for a in connectors.load_all()}
real_screen = {a["name"]: a for a in connectors.screen_view()["connectors"]}

for name in ("calendar", "gmail", "maps"):
    mpath = os.path.join(real_connectors_dir, name, "manifest.json")
    raw = json.load(open(mpath, encoding="utf-8"))
    ok("depends" not in raw, "real %s/manifest.json has no 'depends' key" % name)
    ok(name in real_loaded and real_loaded[name]["ok"] is True
       and real_loaded[name]["depends"] == []
       and real_loaded[name]["depends_met"] is True
       and real_loaded[name]["missing"] == [],
       "real %s loaded() reports depends=[], depends_met=True, missing=[]" % name)
    ok(name in real_screen and real_screen[name]["loaded"] is True
       and real_screen[name]["depends"] == []
       and real_screen[name]["depends_met"] is True
       and real_screen[name]["missing"] == [],
       "real %s screen_view() reports depends=[], depends_met=True, missing=[]" % name)

ok(set(reg.listed_names()) == {
    "check_myself", "my_tools", "my_recent_tool_use", "my_skills", "read_skill",
    "check_my_plan", "search_rules", "suggest_rule", "suggest_goal", "request_blueprint", "my_blueprints", "request_agent_job", "my_agent_jobs",
    "my_routine_notes", "my_mail_rules", "set_mail_rule", "my_talk_queue", "checkin_evidence", "my_triggers", "suggest_trigger", "add_trigger", "my_followups", "track_promise", "close_followup", "my_activity", "hand_off", "my_handoffs", "my_notebooks", "search_notebook", "add_note", "my_plugins", "plugin_parts", "my_plugin_drafts", "change_plugin_draft",
}, "with real connectors off by default, Rivia's door still lists only the 15 built-ins")

shutil.rmtree(TMP, ignore_errors=True)
print("\n%d checks, %d failed" % (CHECKS, FAILED))
sys.exit(1 if FAILED else 0)
