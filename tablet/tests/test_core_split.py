"""The core split, after scheduling, places and scheduler.db were retired (refactor pieces 2 & 3d, Dec 2026):
a stray scheduler.db is ignored, old DBs with a 'migrated_from_scheduler' meta row still open fine, no module
imports the deleted code, and the doors work on a real test server.
Throwaway RIVIA_DIRs and secrets; never touches ~/rivia or ~/.rivia.
    python test_core_split.py
"""
import ast, asyncio, json, os, secrets, socket, sqlite3, subprocess, sys, tempfile, threading, time

import _paths  # tests/_paths.py: the one place tests learn where the code is
_paths.add_code_to_path()
TMP = tempfile.mkdtemp()
os.environ.update(RIVIA_DIR=os.path.join(TMP, "rivia"), RIVIA_DOTDIR=os.path.join(TMP, "dot"),
                  RIVIA_DB=os.path.join(TMP, "auth.db"), RIVIA_JWT_KEY=secrets.token_hex(32),
                  RIVIA_SIGNIN_CHECK="0", RIVIA_GOOGLE_TOKEN_PATH=os.path.join(TMP, "dot", "google_token.json"))
os.makedirs(os.environ["RIVIA_DOTDIR"], mode=0o700)


def ok(cond, label):
    assert cond, label
    print("  ok ·", label)


def run_py(code, rivia_dir, extra_env=None):
    env = dict(os.environ, RIVIA_DIR=rivia_dir, **(extra_env or {}))
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, cwd=str(_paths.CODE))
    if r.returncode != 0:
        print(r.stdout[-2000:], r.stderr[-4000:])
    return r


# ── 1. scheduler.db is retired: never read, never copied, never changed ──
LEGACY = os.path.join(TMP, "legacy")
os.makedirs(LEGACY)
sched_path = os.path.join(LEGACY, "scheduler.db")
src = sqlite3.connect(sched_path)
src.executescript("""
create table meta(key text primary key, value text);
create table tools(name text not null, door text not null, action text not null, preset text not null default '{}',
    description text not null, model integer not null default 1, enabled integer not null default 1,
    updated text not null, primary key (door, name));
create table calls(ts text not null, door text not null, tool text not null, action text not null, ok integer not null,
    code text, ms integer not null);
""")
for k, v in (("gcal_rivia_id", "cal-1"), ("drive_file_id", "legacy-file"), ("drive_marked", "old-mark"),
             ("morning_rundown_date", "2026-11-17")):
    src.execute("insert into meta values(?,?)", (k, v))
src.execute("insert into tools values('custom_tool','app','test.custom','{}','old text',0,1,'2026-11-15')")
for i in range(3):
    src.execute("insert into calls values(?,?,?,?,?,?,?)", ("2026-11-16T10:0%d:00-05:00" % i, "app", "app_arrival",
                                                             "sched.arrival", 1, None, 300))
src.commit()
src.close()
sched_before = open(sched_path, "rb").read()

OPEN_BOTH = """
import json, rivia_gcal as gcal, rivia_store as store, rivia_tools as tools
con = tools.open_db()
state = gcal._state_db()
out = {"tools": con.execute("select count(*) from tools").fetchone()[0],
       "calls": con.execute("select count(*) from calls").fetchone()[0],
       "core_meta": dict(con.execute("select key, value from meta")),
       "state_meta": dict(state.execute("select key, value from meta"))}
con.close()
state.close()
print(json.dumps(out))
"""
r = run_py(OPEN_BOTH, LEGACY)
ok(r.returncode == 0, "core.db and backup-state.db open cleanly alongside a stray scheduler.db")
m1 = json.loads(r.stdout.strip().splitlines()[-1])
ok(m1["tools"] == 0 and m1["calls"] == 0 and m1["core_meta"] == {} and m1["state_meta"] == {},
   "a stray scheduler.db is ignored: nothing is copied into core.db or backup-state.db")
ok(open(sched_path, "rb").read() == sched_before,
   "a stray scheduler.db is left byte-for-byte unchanged")

# A corrupt (non-SQLite) scheduler.db also never causes an error, proving it is never even opened/read.
UNREAD = os.path.join(TMP, "unread")
os.makedirs(UNREAD)
bad_sched = os.path.join(UNREAD, "scheduler.db")
open(bad_sched, "wb").write(b"not a sqlite database")
r = run_py(OPEN_BOTH, UNREAD)
ok(r.returncode == 0 and open(bad_sched, "rb").read() == b"not a sqlite database",
   "a non-SQLite scheduler.db in RIVIA_DIR is neither read nor changed on fresh open")

# An existing DB carrying the old harmless 'migrated_from_scheduler' meta row still opens fine.
EXISTING = os.path.join(TMP, "existing")
os.makedirs(EXISTING)
old_marker = json.dumps({"at": "2026-11-16T00:00:00-0500", "source": "scheduler.db", "counts": {"calls": 1}})
c_old = sqlite3.connect(os.path.join(EXISTING, "core.db"))
c_old.executescript("""
create table meta(key text primary key, value text);
create table tools(name text not null, door text not null, action text not null, preset text not null default '{}',
    description text not null, model integer not null default 1, enabled integer not null default 1,
    updated text not null, primary key (door, name));
create table calls(ts text not null, door text not null, tool text not null, action text not null, ok integer not null,
    code text, ms integer not null);
""")
c_old.execute("insert into meta values(?,?)", ("migrated_from_scheduler", old_marker))
c_old.execute("insert into calls values('2026-11-16T10:00:00-05:00','app','t','a',1,NULL,42)")
c_old.commit()
c_old.close()
s_old = sqlite3.connect(os.path.join(EXISTING, "backup-state.db"))
s_old.execute("create table meta(key text primary key, value text)")
s_old.execute("insert into meta values(?,?)", ("migrated_from_scheduler", old_marker))
s_old.execute("insert into meta values(?,?)", ("drive_file_id.core", "file-123"))
s_old.commit()
s_old.close()
r = run_py(OPEN_BOTH, EXISTING)
ok(r.returncode == 0, "existing core.db and backup-state.db with 'migrated_from_scheduler' meta row open fine")
me = json.loads(r.stdout.strip().splitlines()[-1])
ok(me["calls"] == 1 and me["core_meta"].get("migrated_from_scheduler") == old_marker
   and me["state_meta"].get("drive_file_id.core") == "file-123"
   and me["state_meta"].get("migrated_from_scheduler") == old_marker,
   "existing rows and the harmless 'migrated_from_scheduler' meta row are preserved untouched")

FRESH = os.path.join(TMP, "fresh")
r = run_py(OPEN_BOTH, FRESH)
mf = json.loads(r.stdout.strip().splitlines()[-1])
ok(r.returncode == 0 and mf["calls"] == 0 and mf["state_meta"] == {}
   and not os.path.exists(os.path.join(FRESH, "scheduler.db")),
   "without scheduler.db, core.db and backup-state.db start empty and no scheduler.db is created")

# ── 2. the deleted code stays deleted, and nothing imports it ──
DELETED = {"rivia_sched", "rivia_planner", "rivia_planner_tests", "rivia_places", "rivia_settings", "rivia_approvals",
           "rivia_bots"}


def imports(path):
    # path: an absolute path, or a bare code file name
    tree = ast.parse(open(path if os.path.isabs(path) else _paths.src(path)).read())
    found = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            found |= {a.name for a in n.names}
        elif isinstance(n, ast.ImportFrom) and n.module:
            found.add(n.module)
    return found


code = _paths.code_files()  # raises if it finds fewer than 50 files
_code_names = {os.path.basename(p) for p in code}
ok(not [m for m in DELETED if m + ".py" in _code_names or os.path.exists(os.path.join(_paths.CODE, m + ".py"))],
   "scheduling, places, the settings store and the approval queue are deleted (install 5)")
tests = sorted(str(_paths.TESTS / f_) for f_ in os.listdir(_paths.TESTS) if f_.startswith("test_") and f_.endswith(".py"))
ok(len(tests) >= 2, "the tests folder has its test files to check (%d)" % len(tests))
mods = sorted(code + tests)
users = {f_: sorted(imports(f_) & DELETED) for f_ in mods if imports(f_) & DELETED}
ok(not users, "no module or test imports the deleted code, even inside a function: %s" % users)

# ── 3. the doors build from what is left ──
DOORS = """
import asyncio, json
import rivia_server as rs
from fastmcp import Client
rs.build_doors()
async def main():
    async with Client(rs.app_mcp) as c:
        names = sorted(t.name for t in await c.list_tools())
        cm = (await c.call_tool("check_myself", {}, raise_on_error=False)).structured_content or {}
    async with Client(rs.admin_mcp) as c:
        admin_names = sorted(t.name for t in await c.list_tools())
    print(json.dumps({"names": names, "admin": admin_names, "cm": cm, "loaded": rs.SCHEDULING}))
asyncio.run(main())
"""
r = run_py(DOORS, os.path.join(TMP, "doors"))
ok(r.returncode == 0, "the doors build")
ns = json.loads(r.stdout.strip().splitlines()[-1])
ok(ns["loaded"]["loaded"] is False, "the server notes that scheduling is gone")
ok(set(ns["names"]) == {
    "check_myself", "my_tools", "my_recent_tool_use", "my_skills", "read_skill",
    "check_my_plan", "search_rules", "suggest_rule", "suggest_goal", "request_blueprint", "my_blueprints",
    "request_agent_job", "my_agent_jobs",
    "my_routine_notes", "my_mail_rules", "set_mail_rule", "my_talk_queue", "checkin_evidence", "my_triggers", "suggest_trigger", "add_trigger", "my_followups", "track_promise", "close_followup", "my_activity", "hand_off", "my_handoffs", "my_notebooks", "search_notebook", "add_note", "my_plugins", "plugin_parts", "my_plugin_drafts", "change_plugin_draft",
}, "Rivia's door has her twenty-two registry built-ins: %s" % ns["names"])
ok(set(ns["admin"]) == {"status", "doors", "calls", "restart"},
   "the admin door has its four new tools (piece 8): %s" % ns["admin"])
ok(ns["cm"].get("ok") is True and "uptime_s" in ns["cm"],
   "check_myself works cleanly without scheduling")
ok(not [f_ for f_ in ("scheduler.db", "places.db", "approvals.db")
        if os.path.exists(os.path.join(TMP, "doors", f_))],
   "building and calling the doors creates none of the deleted DBs")

# ── 5. a test instance on another port: tools/list on /rivia/v1/mcp, and app tools round-trip ──
import uvicorn
import rivia_auth as ra
import rivia_server as rs
import rivia_tools as tools
from fastmcp import Client

tools.reset_install()
# No part registers row tools since refactor piece 2, so this test-only row keeps the row-tool path covered: the description's fixed lines, the call and the call log.
from fastmcp.tools import tool as _tool


def _echo_fn(word: str = "hi") -> dict:
    return tools.ok_reply(kind="echo", data={"word": word})


tools.register({"test.echo": {"fn": _tool(_echo_fn), "lockable": (), "py_params": {"word": "word"}, "doors": ("app",),
                              "kind": "echo", "time_bearing": False, "description": "Test only."}},
               ({"name": "test_echo", "door": "app", "action": "test.echo", "preset": {},
                 "description": "Test only: says the word back.", "model": 0, "enabled": 1},))
with socket.socket() as s_:
    s_.bind(("127.0.0.1", 0))
    PORT = s_.getsockname()[1]
server = uvicorn.Server(uvicorn.Config(rs.public_app(), host="127.0.0.1", port=PORT, log_level="warning"))
threading.Thread(target=server.run, daemon=True).start()
for _ in range(200):
    if server.started:
        break
    time.sleep(0.05)
ok(server.started and PORT != 8787, "a test server is up on port %d (not the live 8787)" % PORT)
APP_TOKEN = ra.mint_door_token("app")["token"]
ADMIN_TOKEN = ra.mint_door_token("admin")["token"]
# Refactor piece 9: Rivia's three registry tools plus test_echo (this file's own row tool via the core.db adapter)
EXPECTED = {
    "check_myself", "my_tools", "my_recent_tool_use", "my_skills", "read_skill",
    "check_my_plan", "search_rules", "suggest_rule", "suggest_goal", "request_blueprint", "my_blueprints",
    "request_agent_job", "my_agent_jobs",
    "my_routine_notes", "my_mail_rules", "set_mail_rule", "my_talk_queue", "checkin_evidence", "my_triggers", "suggest_trigger", "add_trigger", "my_followups", "track_promise", "close_followup", "my_activity", "hand_off", "my_handoffs", "my_notebooks", "search_notebook", "add_note", "my_plugins", "plugin_parts", "my_plugin_drafts", "change_plugin_draft", "test_echo",
}


async def over_http():
    async with Client("http://127.0.0.1:%d/rivia/v1/mcp" % PORT, auth=APP_TOKEN) as c:
        names = {t.name for t in await c.list_tools()}
        tl = {t.name: t for t in await c.list_tools()}
        pl = (await c.call_tool("test_echo", {"word": "rivia"}, raise_on_error=False)).structured_content or {}
        mt = (await c.call_tool("my_tools", {}, raise_on_error=False)).structured_content or {}
        cm = (await c.call_tool("check_myself", {}, raise_on_error=False)).structured_content or {}
    async with Client("http://127.0.0.1:%d/hub/v1/mcp" % PORT, auth=ADMIN_TOKEN) as c:
        admin_names = {t.name for t in await c.list_tools()}
    return names, tl, pl, mt, cm, admin_names


names, tl, pl, mt, cm, admin_names = asyncio.run(over_http())
ok(names == EXPECTED, "tools/list on /rivia/v1/mcp returns exactly the expected tools: %s" % sorted(names))
ok(tools.FAIL_RULE.split(".")[0] in (tl["test_echo"].description or ""),
   "a row tool's description includes the failed-tool rule")
ok(pl.get("ok") is True and pl.get("kind") == "echo" and pl["data"] == {"word": "rivia"},
   "a row tool round-trips over HTTP")
mt_names = {t["name"] for t in mt["tools"]}
ok(mt.get("ok") is True and mt_names == EXPECTED
   and not ({"app_places", "app_arrival", "app_pin_place", "app_open"} & mt_names),
   "my_tools round-trips from the registry, without the retired place tools")
ok(cm.get("ok") is True and "uptime_s" in cm and "selftest_ok" not in cm,
   "check_myself round-trips cleanly without selftest_ok")
ok("restart" in admin_names and "restart" not in names, "restart stays on /hub/v1/mcp only")
ADMIN_EXPECTED = {"status", "doors", "calls", "restart"}
ok(admin_names == ADMIN_EXPECTED, "tools/list on /hub/v1/mcp returns exactly the expected tools: %s" % sorted(admin_names))
ok(not [n for n in names | admin_names if "emotion" in n or "line" in n or "inject" in n],
   "Layer 1 live (Nov 26) added no tool on either door: the line is served via GET /phone/v1/turn/context")


def _get(path, token=None):
    import urllib.error, urllib.request
    req = urllib.request.Request("http://127.0.0.1:%d%s" % (PORT, path))
    if token:
        req.add_header("authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=10) as r_:
            return r_.status, json.loads(r_.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, None


st_, body_ = _get("/phone/v1/turn/context", APP_TOKEN)
ok(st_ == 200 and set(body_) == {"ok", "line", "shadow", "style", "delivery", "caution", "permissions", "memory", "actions", "routine_notes_waiting", "talk", "approvals_waiting"}
   and body_["shadow"] is False and body_["actions"] == [] and body_["routine_notes_waiting"] == 0,
   "the real server serves GET /phone/v1/turn/context on the app door: %s" % json.dumps(body_))
ok(_get("/phone/v1/turn/context", ADMIN_TOKEN)[0] == 403 and _get("/phone/v1/turn/context")[0] == 401,
   "and only to the app token (admin 403, none 401)")
# Refactor piece 4: the phone routes and door isolation
def _post(path, token=None, body=b"{}"):
    import urllib.error, urllib.request
    req = urllib.request.Request("http://127.0.0.1:%d%s" % (PORT, path), data=body, method="POST")
    req.add_header("content-type", "application/json")
    if token:
        req.add_header("authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=10) as r_:
            return r_.status
    except urllib.error.HTTPError as e:
        return e.code


for new in ("/phone/v1/screens/emotion", "/phone/v1/screens/trust", "/phone/v1/screens/progress",
            "/phone/v1/screens/reading", "/phone/v1/screens/style", "/phone/v1/screens/appraisal",
            "/phone/v1/screens/toggles", "/phone/v1/screens/memory"):
    ok(_get(new, APP_TOKEN)[0] == 200 and _get(new, ADMIN_TOKEN)[0] == 403 and _get(new)[0] == 401,
       "GET %s: app token 200, admin token 403, none 401" % new)
ok(_get("/hub/v1/mcp", APP_TOKEN)[0] == 403 and _get("/rivia/v1/mcp", ADMIN_TOKEN)[0] == 403
   and _get("/phone/v1/screens/trust", ADMIN_TOKEN)[0] == 403 and _post("/hub/v1/mcp", APP_TOKEN) == 403
   and _post("/rivia/v1/mcp", ADMIN_TOKEN) == 403 and _post("/phone/v1/turn/words", ADMIN_TOKEN) == 403,
   "the app token is refused on /hub/, the admin token on /rivia/ and /phone/ (403)")
ok(_post("/phone/v1/unlock", APP_TOKEN) == 404 and _post("/phone/v1/mcp", APP_TOKEN) == 404
   and _post("/rivia/v1/unlock", APP_TOKEN) == 404 and _post("/mcp", APP_TOKEN) == 404, "nothing else answers: 404")
ok(_post("/phone/v1/login", None, b"{}") != 404 and _post("/phone/v1/login", None, b"{}") != 401,
   "POST /phone/v1/login is open (no bearer) and is a real route (its sign-in is tested in test_app_login.py)")
calls = tools.list_call_rows(limit=50)
echo = [c_ for c_ in calls if c_["tool"] == "test_echo"]
ok(echo and echo[0]["action"] == "test.echo" and echo[0]["ok"] is True and echo[0]["ms"] is not None
   and all(c_["door"] == "app" for c_ in calls), "the calls land in core.db's call log, with their ms")
server.should_exit = True
print("\nCORE SPLIT PASS")
