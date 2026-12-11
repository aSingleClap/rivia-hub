"""Apps, part 1 (tablet): plug-and-play app system end to end.
Tests manifest validation, AST import guard, kit mood-safety boundary, loader isolation,
live per-app switch filtering, per-app private DB storage (700/600), reset-trap survival,
RIVIA_APPS master off, Hub status parts.apps, and automatic discovery of apps/<name>/tests/test_*.py.

Throwaway RIVIA_DIR and secrets; never touches ~/rivia, ~/.rivia or live code.
    python test_apps.py
"""
import ast
import asyncio
import copy
import json
import os
import secrets
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request

import _paths  # tests/_paths.py: the one place tests learn where the code is
_paths.add_code_to_path()

TMP = tempfile.mkdtemp()
DOT = os.path.join(TMP, "dot")
os.makedirs(DOT, mode=0o700)
RIVIA_DIR = os.path.join(TMP, "rivia")
os.makedirs(os.path.join(RIVIA_DIR, "logs"), exist_ok=True)
os.makedirs(os.path.join(RIVIA_DIR, "state"), exist_ok=True)
FIXTURE_APPS = str(_paths.FIXTURES / "apps")

os.environ.update(
    RIVIA_DIR=RIVIA_DIR,
    RIVIA_HOME=RIVIA_DIR,
    RIVIA_DOTDIR=DOT,
    RIVIA_DB=os.path.join(TMP, "auth.db"),
    HOME=TMP,
    RIVIA_ISSUER="https://mcp.rivia.observer",
    RIVIA_JWT_KEY=secrets.token_hex(32),
    RIVIA_SIGNIN_CHECK="0",
    RIVIA_BODY_COLLECTOR="0",
    RIVIA_DREAM="0",
    RIVIA_GOOGLE_TOKEN_PATH=os.path.join(DOT, "google_token.json"),
    RIVIA_APPS_DIR=FIXTURE_APPS,
)
os.environ.pop("RIVIA_APPS", None)
os.environ.pop("RIVIA_TEST_SNEAKY_RAN", None)

import uvicorn  # noqa: E402
from fastmcp import Client  # noqa: E402

import rivia_appkit as appkit  # noqa: E402
import rivia_apps as apps  # noqa: E402
import rivia_auth as ra  # noqa: E402
import rivia_paths  # noqa: E402
import rivia_phone_paths as phone_paths  # noqa: E402
import rivia_registry as reg  # noqa: E402
import rivia_server as rs  # noqa: E402
import rivia_time as rtime  # noqa: E402
import rivia_toggles as toggles  # noqa: E402
import rivia_tools as tools  # noqa: E402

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


# =============================================================================
print("1. Kit mood-safety, helpers and part-2 stubs")
# =============================================================================
kit_src = open(_paths.src("rivia_appkit.py"), encoding="utf-8").read()
for banned in ("rivia_emotion", "nudge", "set_switch", "set_mode", "rivia_memory"):
    ok(banned not in kit_src, "rivia_appkit.py source contains no %r" % banned)

ok(appkit.ok(greeting="hi") == {"ok": True, "greeting": "hi"}, "appkit.ok builds flat ok=True dict")
fail_rep = appkit.fail("bad_input", "missing date")
ok(fail_rep["ok"] is False and fail_rep["code"] == "bad_input"
   and fail_rep["error"] == {"code": "bad_input", "msg": "missing date"},
   "appkit.fail builds ok=False dict with code and error details: %s" % fail_rep)
now_dt = appkit.now()
ok(now_dt.tzinfo == rtime.TZ and len(appkit.today()) == 10 and appkit.today().count("-") == 2,
   "appkit.now() and appkit.today() return New York time via rivia_time")

for stub_name, call_stub in (
    ("google_token", lambda: appkit.google_token("hello", [])),
    ("log_use", lambda: appkit.log_use("hello", "hello_greet", "said hi")),
    ("request_confirm", lambda: appkit.request_confirm("hello", "mark", "record mark")),
):
    raised_ni = False
    try:
        call_stub()
    except NotImplementedError:
        raised_ni = True
    ok(raised_ni, "appkit.%s is a documented TODO stub raising NotImplementedError" % stub_name)

expect_value_error(lambda: appkit.app_dir("../escape"), "appkit.app_dir rejects path traversal")
expect_value_error(lambda: appkit.open_db("hello", "../escape.db"), "appkit.open_db rejects path traversal filename")
expect_value_error(lambda: appkit.open_db("hello", "google_token.db"), "appkit.open_db rejects token-named DB")


# =============================================================================
print("2. Manifest validation rules")
# =============================================================================
hello_dir = os.path.join(FIXTURE_APPS, "hello")
valid_manifest = json.load(open(os.path.join(hello_dir, "manifest.json"), encoding="utf-8"))
norm = apps.validate_manifest(valid_manifest, hello_dir)
ok(norm["name"] == "hello" and len(norm["tools"]) == 2 and norm["google_scopes"] == [],
   "validate_manifest accepts valid hello manifest")

m_scopes = copy.deepcopy(valid_manifest)
m_scopes["google_scopes"] = ["https://www.googleapis.com/auth/calendar.events.readonly"]
m_scopes["remember_default"] = "details"
ok(apps.validate_manifest(m_scopes, hello_dir)["google_scopes"] == m_scopes["google_scopes"],
   "validate_manifest accepts and preserves google_scopes list of strings")

m_missing = copy.deepcopy(valid_manifest)
del m_missing["description"]
expect_value_error(lambda: apps.validate_manifest(m_missing, hello_dir), "rejects missing key", "missing")

m_unknown = copy.deepcopy(valid_manifest)
m_unknown["extra"] = 1
expect_value_error(lambda: apps.validate_manifest(m_unknown, hello_dir), "rejects unknown key", "unknown")

m_badname = copy.deepcopy(valid_manifest)
m_badname["name"] = "Bad-Name"
expect_value_error(lambda: apps.validate_manifest(m_badname, hello_dir, folder_name="Bad-Name"),
                   "rejects invalid app name", "bad app name")

m_mismatch = copy.deepcopy(valid_manifest)
expect_value_error(lambda: apps.validate_manifest(m_mismatch, hello_dir, folder_name="other"),
                   "rejects name != folder name", "does not match")

m_escape = copy.deepcopy(valid_manifest)
m_escape["module"] = "../sneaky/sneaky_app.py"
expect_value_error(lambda: apps.validate_manifest(m_escape, hello_dir),
                   "rejects module escaping app folder", "inside the app folder")

m_nonpy = copy.deepcopy(valid_manifest)
m_nonpy["module"] = "manifest.json"
expect_value_error(lambda: apps.validate_manifest(m_nonpy, hello_dir),
                   "rejects non-.py module", ".py")

m_prefix = copy.deepcopy(valid_manifest)
m_prefix["tools"][0]["name"] = "other_greet"
expect_value_error(lambda: apps.validate_manifest(m_prefix, hello_dir),
                   "rejects tool name without '<app>_' prefix", "hello_")

m_forbid = copy.deepcopy(valid_manifest)
m_forbid["tools"][0]["name"] = "status"
expect_value_error(lambda: apps.validate_manifest(m_forbid, hello_dir),
                   "rejects rivia_registry forbidden name", "forbidden")

m_phone = copy.deepcopy(valid_manifest)
m_phone["tools"][0]["name"] = "hello_phone_check"
expect_value_error(lambda: apps.validate_manifest(m_phone, hello_dir),
                   "rejects tool name containing 'phone'", "phone")

# Verify reuse of rivia_phone_paths segments (e.g. 'emotion', 'ping', 'toggles')
derived_segs = apps._phone_segments()
ok({"emotion", "ping", "toggles", "memory", "reading"} <= derived_segs
   and any(p.startswith(phone_paths.PREFIX) for p in phone_paths.PATHS),
   "phone segments are derived from rivia_phone_paths.PATHS")
m_seg = copy.deepcopy(valid_manifest)
m_seg["tools"][0]["name"] = "hello_toggles_read"
expect_value_error(lambda: apps.validate_manifest(m_seg, hello_dir),
                   "rejects tool name containing a /phone/v1/ segment", "toggles")

m_dup = copy.deepcopy(valid_manifest)
m_dup["tools"][1]["name"] = "hello_greet"
expect_value_error(lambda: apps.validate_manifest(m_dup, hello_dir), "rejects duplicate tool names", "duplicate")

for bad_budget in (0, 26, -1, True):
    m_b = copy.deepcopy(valid_manifest)
    m_b["tools"][0]["time_budget_s"] = bad_budget
    expect_value_error(lambda m_=m_b: apps.validate_manifest(m_, hello_dir),
                       "rejects time_budget_s=%r" % (bad_budget,), "time_budget_s")

m_kind = copy.deepcopy(valid_manifest)
m_kind["tools"][0]["kind"] = "writes"
expect_value_error(lambda: apps.validate_manifest(m_kind, hello_dir), "rejects invalid kind", "kind")

m_rem = copy.deepcopy(valid_manifest)
m_rem["remember_default"] = "always"
expect_value_error(lambda: apps.validate_manifest(m_rem, hello_dir), "rejects invalid remember_default", "remember_default")

m_badscopes = copy.deepcopy(valid_manifest)
m_badscopes["google_scopes"] = "not-a-list"
expect_value_error(lambda: apps.validate_manifest(m_badscopes, hello_dir), "rejects non-list google_scopes", "google_scopes")


# =============================================================================
print("3. AST import guard over real tablet/apps/ and fixture apps")
# =============================================================================
def ast_scan_tree(apps_root):
    """Independently parse every .py under apps_root and return {rel_path: [violations]}."""
    found = {}
    if not os.path.isdir(apps_root):
        return found
    for app_name in sorted(os.listdir(apps_root)):
        app_folder = os.path.join(apps_root, app_name)
        if not os.path.isdir(app_folder) or app_name.startswith(".") or app_name == "__pycache__":
            continue
        for root, dirs, files in os.walk(app_folder):
            dirs[:] = sorted(d for d in dirs if d != "__pycache__")
            for f in sorted(files):
                if not f.endswith(".py"):
                    continue
                full = os.path.join(root, f)
                # Ensure ast.parse succeeds on every app file
                ast.parse(open(full, encoding="utf-8").read(), filename=full)
                rel = os.path.relpath(full, apps_root)
                found[rel] = apps.scan_py_imports(full, app_folder)
    return found


real_apps_dir = os.path.join(str(_paths.CODE), "apps")
real_scan = ast_scan_tree(real_apps_dir)
ok(all(not v for v in real_scan.values()), "every .py under tablet/apps/ passes import guard: %s" % real_scan)

fixture_scan = ast_scan_tree(FIXTURE_APPS)
ok(len(fixture_scan) >= 4, "guard scanned at least the 4 fixture apps (non-vacuous): %s" % sorted(fixture_scan))
for clean_rel in ("hello/hello_app.py", "broken_import/broken_app.py", "bad_manifest/bad_app.py"):
    ok(clean_rel in fixture_scan and fixture_scan[clean_rel] == [],
       "clean fixture %s passes import guard" % clean_rel)
sneaky_hits = fixture_scan.get("sneaky/sneaky_app.py", [])
ok(bool(sneaky_hits) and any("rivia_emotion" in h for h in sneaky_hits),
   "guard catches sneaky fixture importing rivia_emotion: %s" % sneaky_hits)

# Also verify folder-name and non-rivia core/mind module imports (e.g. baseline, core) are rejected.
probe_dir = os.path.join(TMP, "import_probe")
os.makedirs(probe_dir, exist_ok=True)
probe_py = os.path.join(probe_dir, "p.py")
with open(probe_py, "w", encoding="utf-8") as fh:
    fh.write("import baseline\nfrom core import rivia_store\nimport rivia_toggles\n")
probe_hits = apps.scan_py_imports(probe_py, probe_dir)
ok(len(probe_hits) == 3, "AST guard rejects baseline, core.*, and rivia_toggles: %s" % probe_hits)


# =============================================================================
print("4. End-to-end real server (public_app): loader, switches, tools, DB 700/600, Hub status")
# =============================================================================
with socket.socket() as s:
    s.bind(("127.0.0.1", 0))
    PORT = s.getsockname()[1]

sys_path_before = list(sys.path)
server = uvicorn.Server(uvicorn.Config(rs.public_app(), host="127.0.0.1", port=PORT, log_level="warning"))
threading.Thread(target=server.run, daemon=True).start()
for _ in range(200):
    if server.started:
        break
    time.sleep(0.05)
ok(server.started, "real test server started despite broken_import, bad_manifest and sneaky apps")
ok(os.environ.get("RIVIA_TEST_SNEAKY_RAN") is None,
   "sneaky app was refused by AST check BEFORE module execution")
ok("rivia_app_hello" in sys.modules and hello_dir not in sys.path and FIXTURE_APPS not in sys.path,
   "hello loaded as rivia_app_hello via spec_from_file_location without adding app dir to sys.path")
ok(not os.path.exists(os.path.join(RIVIA_DIR, "apps", "hello")),
   "loader never creates ~/rivia/apps/<name>/ (created on first use by kit only)")

loaded_now = {a["name"]: a for a in apps.loaded()}
ok(set(loaded_now) == {"hello", "broken_import", "bad_manifest", "sneaky"},
   "loaded() reports all four fixture apps: %s" % sorted(loaded_now))
ok(loaded_now["hello"]["ok"] is True and loaded_now["hello"]["error"] is None
   and loaded_now["hello"]["tools"] == ["hello_greet", "hello_mark"]
   and loaded_now["hello"]["switch"] is False and loaded_now["hello"]["data_bytes"] == 0,
   "hello loaded ok with switch off and 0 data_bytes: %s" % loaded_now["hello"])
for bad_app in ("broken_import", "bad_manifest", "sneaky"):
    rec = loaded_now[bad_app]
    ok(rec["ok"] is False and bool(rec["error"]) and ":" in rec["error"]
       and rec["tools"] == [] and rec["switch"] is False,
       "%s refused cleanly with reason (%s)" % (bad_app, rec["error"]))
    ok(("app.%s" % bad_app) not in toggles.BY_ID,
       "refused app %s left no switch in rivia_toggles" % bad_app)
    ok(not [e for e in reg.REGISTRY if e.source == ("app:%s" % bad_app)],
       "refused app %s left no tools in rivia_registry" % bad_app)

BASE = "http://127.0.0.1:%d" % PORT
APP_TOK = ra.mint_door_token("app", 1)["token"]
ADMIN_TOK = ra.mint_door_token("admin", 1)["token"]


def get_json(path, token):
    req = urllib.request.Request(BASE + path, headers={"Authorization": "Bearer " + token})
    with urllib.request.urlopen(req, timeout=10) as r:
        return r.status, json.loads(r.read().decode())


async def run_e2e():
    RIVIA_URL = BASE + "/rivia/v1/mcp"
    HUB_URL = BASE + "/hub/v1/mcp"

    # (2) With app.hello OFF (default): only 3 built-ins listed, direct call returns switched_off.
    async with Client(RIVIA_URL, auth=APP_TOK) as c:
        listed_off = {t.name for t in await c.list_tools()}
        greet_off = (await c.call_tool("hello_greet", {}, raise_on_error=False)).structured_content or {}
    ok(listed_off == {"check_myself", "my_tools", "my_recent_tool_use"},
       "with app.hello OFF (default), tools/list shows only the three built-ins: %s" % sorted(listed_off))
    ok(greet_off == {"ok": False, "code": "switched_off"},
       "calling hello_greet while app.hello is OFF returns switched_off: %s" % greet_off)

    st_p0, p0 = get_json("/phone/v1/ping", APP_TOK)
    ok(st_p0 == 200 and p0["switches"].get("app.hello") is False
       and p0["tool_budgets"] == {"check_myself": 10, "my_recent_tool_use": 5, "my_tools": 5},
       "ping shows app.hello=false and only built-in tool_budgets while off")
    ver_off = p0["tools_version"]

    st_t0, t0 = get_json("/phone/v1/screens/toggles", APP_TOK)
    p_hello = [p for p in t0["pieces"] if p["id"] == "app.hello"][0]
    ok(st_t0 == 200 and p_hello["layer"] == 10 and p_hello["state"] == "off" and p_hello["title"] == "Hello app",
       "GET /phone/v1/screens/toggles includes app.hello at layer 10 (off)")

    # (3) Turn app.hello ON via toggles.set_switch (door app_button): tools appear, call works & logs, ping updates.
    toggles.set_switch("app.hello", True, door="app_button", note="enable hello app")
    async with Client(RIVIA_URL, auth=APP_TOK) as c:
        listed_on = {t.name for t in await c.list_tools()}
        greet_on = (await c.call_tool("hello_greet", {}, raise_on_error=False)).structured_content or {}
        mt_on = (await c.call_tool("my_tools", {}, raise_on_error=False)).structured_content or {}
        mark_on = (await c.call_tool("hello_mark", {"note": "first-mark"}, raise_on_error=False)).structured_content or {}

    ok(listed_on == {"check_myself", "my_tools", "my_recent_tool_use", "hello_greet", "hello_mark"},
       "turning app.hello ON makes hello_greet and hello_mark appear in tools/list: %s" % sorted(listed_on))
    ok(greet_on == {"ok": True, "greeting": "hi"},
       "calling hello_greet works: %s" % greet_on)
    mt_map = {t["name"]: t for t in mt_on["tools"]}
    ok(mt_map["hello_greet"]["label"] == "Hello" and mt_map["hello_greet"]["kind"] == "reads"
       and mt_map["hello_mark"]["label"] == "Hello" and mt_map["hello_mark"]["kind"] == "acts"
       and mt_map["hello_mark"]["mode"] == 1,
       "my_tools reports hello tools with label 'Hello', kinds reads/acts, and mode 1")

    call_rows = tools.list_call_rows(limit=50, door="app", tool="hello_greet")
    ok(any(r["ok"] is True and r["door"] == "app" and r["tool"] == "hello_greet" for r in call_rows),
       "hello_greet call is logged in core.db calls (door app)")

    st_p1, p1 = get_json("/phone/v1/ping", APP_TOK)
    ok(st_p1 == 200 and p1["tools_version"] != ver_off
       and p1["switches"].get("app.hello") is True
       and p1["tool_budgets"].get("hello_greet") == 5
       and p1["tool_budgets"].get("hello_mark") == 8,
       "ping tools_version changed and tool_budgets includes hello tools: %s" % p1["tool_budgets"])

    # (4) hello_mark wrote into <temp RIVIA_DIR>/apps/hello/hello.db (folder 700, file 600).
    ok(mark_on.get("ok") is True and mark_on.get("marked") is True and mark_on.get("count") == 1,
       "hello_mark succeeded and recorded row #1: %s" % mark_on)
    hello_data_dir = os.path.join(RIVIA_DIR, "apps", "hello")
    hello_db_path = os.path.join(hello_data_dir, "hello.db")
    ok(os.path.isdir(hello_data_dir) and stat.S_IMODE(os.stat(hello_data_dir).st_mode) == 0o700,
       "hello app data folder exists under temp RIVIA_DIR with mode 700")
    ok(os.path.isfile(hello_db_path) and stat.S_IMODE(os.stat(hello_db_path).st_mode) == 0o600,
       "hello.db exists with mode 600")
    con = sqlite3.connect(hello_db_path)
    try:
        rows = con.execute("select note from marks").fetchall()
    finally:
        con.close()
    ok(rows == [("first-mark",)], "hello_mark wrote its row to hello.db: %s" % rows)

    # (7) Hub status parts.apps lists hello ok (switch on, data_bytes > 0) and the three refused apps.
    async with Client(HUB_URL, auth=ADMIN_TOK) as hc:
        hub_st = (await hc.call_tool("status", {}, raise_on_error=False)).structured_content or {}
    ok(hub_st.get("ok") is True and isinstance(hub_st.get("parts"), dict)
       and isinstance(hub_st["parts"].get("apps"), list),
       "Hub status returns parts.apps list")
    hub_apps = {a["name"]: a for a in hub_st["parts"]["apps"]}
    ok(set(hub_apps) == {"hello", "broken_import", "bad_manifest", "sneaky"},
       "Hub status parts.apps lists hello and all three refused apps")
    ok(hub_apps["hello"]["ok"] is True and hub_apps["hello"]["label"] == "Hello"
       and hub_apps["hello"]["version"] == "1.0.0" and hub_apps["hello"]["switch"] is True
       and hub_apps["hello"]["tools"] == ["hello_greet", "hello_mark"]
       and hub_apps["hello"]["data_bytes"] > 0 and hub_apps["hello"]["error"] is None,
       "Hub status reports hello ok, switch on, tools and non-zero data_bytes: %s" % hub_apps["hello"])
    for bad_app in ("broken_import", "bad_manifest", "sneaky"):
        ok(hub_apps[bad_app]["ok"] is False and bool(hub_apps[bad_app]["error"]),
           "Hub status reports %s failed with reason: %s" % (bad_app, hub_apps[bad_app]["error"]))


asyncio.run(run_e2e())
server.should_exit = True


# =============================================================================
print("5. Reset-trap survival across reload without hello, and RIVIA_APPS=0")
# =============================================================================
# Turn l7 OFF alongside saved app.hello=True.
toggles.set_switch("l7", False, door="app_button", note="keep l7 off across missing app")
saved_before = json.load(open(toggles.path()))["choices"]
ok(saved_before.get("app.hello") is True and saved_before.get("l7") is False,
   "toggles.json has both app.hello=True and l7=False before reload")

# Reload with an empty apps folder (hello missing).
empty_apps = os.path.join(TMP, "empty_apps")
os.makedirs(empty_apps, exist_ok=True)
os.environ["RIVIA_APPS_DIR"] = empty_apps
apps.load_all()
ok(apps.loaded() == [] and "app.hello" not in toggles.BY_ID,
   "reloading without hello unregisters app.hello")
ok(not toggles.runs("l7"), "missing app.hello does NOT reset l7 to default")
v_missing = toggles.view()
ok(bool(v_missing["problems"]) and "app.hello" in v_missing["problems"][0],
   "missing app.hello is noted plainly in problems")
toggles.set_switch("l5", False, door="app_button")
saved_mid = json.load(open(toggles.path()))["choices"]
ok(saved_mid.get("app.hello") is True and saved_mid.get("l7") is False and saved_mid.get("l5") is False,
   "set_switch preserves saved app.hello=True while hello is missing: %s" % saved_mid)

# Reload with hello back: saved app.hello=True applies immediately!
os.environ["RIVIA_APPS_DIR"] = FIXTURE_APPS
apps.load_all()
ok(toggles.runs("app.hello") is True and not toggles.runs("l7") and not toggles.runs("l5")
   and toggles.view()["problems"] == [],
   "reloading with hello back restores app.hello=True, keeps other switches, and clears problems")

# (6) RIVIA_APPS=0 loads nothing.
os.environ["RIVIA_APPS"] = "0"
res_off = apps.load_all()
ok(res_off == [] and apps.loaded() == []
   and not [e for e in reg.REGISTRY if e.source.startswith("app:")]
   and not [p for p in toggles.P if p["layer"] == 10],
   "RIVIA_APPS=0 loads nothing (no apps, no app tools, no layer-10 switches)")
os.environ.pop("RIVIA_APPS", None)


# =============================================================================
print("6. Hub page Apps section check & automatic per-app test discovery")
# =============================================================================
hub_html = os.path.join(str(_paths.REPO), "public", "index.html")
if os.path.isfile(hub_html):
    html_src = open(hub_html, encoding="utf-8").read()
    ok("statusAppsCard" in html_src and "statusAppsKv" in html_src and "renderStatusApps" in html_src
       and "st.parts.apps" in html_src,
       "public/index.html renders the Status view Apps section from st.parts.apps")

# Automatically run every tablet/apps/<name>/tests/test_*.py via subprocess (none yet).
app_test_files = []
if os.path.isdir(real_apps_dir):
    for app_name in sorted(os.listdir(real_apps_dir)):
        tdir = os.path.join(real_apps_dir, app_name, "tests")
        if os.path.isdir(tdir):
            for tf in sorted(os.listdir(tdir)):
                if tf.startswith("test_") and tf.endswith(".py"):
                    app_test_files.append(os.path.join(tdir, tf))
for tp in app_test_files:
    r = subprocess.run([sys.executable, tp], capture_output=True, text=True, timeout=120)
    ok(r.returncode == 0, "app test %s passes (%s)" % (os.path.relpath(tp, real_apps_dir), (r.stderr or r.stdout)[-300:]))
ok(True, "checked tablet/apps/<name>/tests/test_*.py (%d app test file(s))" % len(app_test_files))


print("\n%d checks, %d failed" % (CHECKS, FAILED))
sys.exit(1 if FAILED else 0)
