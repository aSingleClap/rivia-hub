"""The core split, after scheduling, places and scheduler.db were retired (refactor pieces 2 & 3d, Dec 2026):
a stray scheduler.db is ignored, old DBs with a 'migrated_from_scheduler' meta row still open fine, no module
imports the deleted code, and the doors work on a real test server.
Throwaway RIVIA_DIRs and secrets; never touches ~/rivia or ~/.rivia.
    python test_core_split.py
"""
import ast, asyncio, json, os, secrets, socket, sqlite3, subprocess, sys, tempfile, threading, time

HERE = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp()
os.environ.update(RIVIA_DIR=os.path.join(TMP, "rivia"), RIVIA_DOTDIR=os.path.join(TMP, "dot"),
                  RIVIA_DB=os.path.join(TMP, "auth.db"), RIVIA_JWT_KEY=secrets.token_hex(32),
                  RIVIA_SIGNIN_CHECK="0", RIVIA_GOOGLE_TOKEN_PATH=os.path.join(TMP, "dot", "google_token.json"))
os.makedirs(os.environ["RIVIA_DOTDIR"], mode=0o700)
sys.path.insert(0, HERE)


def ok(cond, label):
    assert cond, label
    print("  ok ·", label)


def run_py(code, rivia_dir, extra_env=None):
    env = dict(os.environ, RIVIA_DIR=rivia_dir, **(extra_env or {}))
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, cwd=HERE)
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
    tree = ast.parse(open(os.path.join(HERE, path)).read())
    found = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            found |= {a.name for a in n.names}
        elif isinstance(n, ast.ImportFrom) and n.module:
            found.add(n.module)
    return found


ok(not [m for m in DELETED if os.path.exists(os.path.join(HERE, m + ".py"))],
   "scheduling, places, the settings store and the approval queue are deleted (install 5)")
mods = sorted([f_ for f_ in os.listdir(HERE) if f_.endswith(".py")]
              + ["tests/" + f_ for f_ in os.listdir(os.path.join(HERE, "tests")) if f_.endswith(".py")])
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
        hs = (await c.call_tool("hub_status", {}, raise_on_error=False)).structured_content or {}
    async with Client(rs.admin_mcp) as c:
        admin_names = sorted(t.name for t in await c.list_tools())
    print(json.dumps({"names": names, "admin": admin_names, "hs": hs, "loaded": rs.SCHEDULING}))
asyncio.run(main())
"""
r = run_py(DOORS, os.path.join(TMP, "doors"))
ok(r.returncode == 0, "the doors build")
ns = json.loads(r.stdout.strip().splitlines()[-1])
ok(ns["loaded"]["loaded"] is False, "the server notes that scheduling is gone")
ok(set(ns["names"]) == {"get_tablet_battery", "hub_status", "list_tools", "list_calls", "health_status"},
   "the app door has battery, the hub tools and health_status: %s" % ns["names"])
ok(set(ns["admin"]) == {"hub_status", "list_tools", "list_calls", "restart_server"},
   "the admin door has its four tools: %s" % ns["admin"])
ok(ns["hs"].get("ok") is True and ns["hs"].get("scheduling") == "removed",
   "hub_status works and says scheduling is removed (refactor piece 2)")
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
# Refactor piece 2 (Dec 6): neither scheduling nor places registers tools; test_echo is this file's own row tool
EXPECTED = {"get_tablet_battery", "hub_status", "list_tools", "list_calls", "health_status",  # 4.8
            "test_echo"}


async def over_http():
    async with Client("http://127.0.0.1:%d/rivia/v1/mcp" % PORT, auth=APP_TOKEN) as c:
        names = {t.name for t in await c.list_tools()}
        tl = {t.name: t for t in await c.list_tools()}
        pl = (await c.call_tool("test_echo", {"word": "rivia"}, raise_on_error=False)).structured_content or {}
        lt = (await c.call_tool("list_tools", {}, raise_on_error=False)).structured_content or {}
        hs = (await c.call_tool("hub_status", {}, raise_on_error=False)).structured_content or {}
    async with Client("http://127.0.0.1:%d/hub/v1/mcp" % PORT, auth=ADMIN_TOKEN) as c:
        admin_names = {t.name for t in await c.list_tools()}
    # PR A (piece 4): the old names answer the same tools until PR B
    async with Client("http://127.0.0.1:%d/app/mcp" % PORT, auth=APP_TOKEN) as c:
        old_names = {t.name for t in await c.list_tools()}
        old_pl = (await c.call_tool("test_echo", {"word": "old"}, raise_on_error=False)).structured_content or {}
    async with Client("http://127.0.0.1:%d/admin/mcp" % PORT, auth=ADMIN_TOKEN) as c:
        old_admin = {t.name for t in await c.list_tools()}
    return names, tl, pl, lt, hs, admin_names, old_names, old_pl, old_admin


names, tl, pl, lt, hs, admin_names, old_names, old_pl, old_admin = asyncio.run(over_http())
ok(old_names == names and old_admin == admin_names and old_pl.get("data") == {"word": "old"},
   "until PR B the old /app/mcp and /admin/mcp list the same tools as /rivia/v1/mcp and /hub/v1/mcp, and call them")
ok(names == EXPECTED, "tools/list on /rivia/v1/mcp returns exactly the expected tools: %s" % sorted(names))
ok(tools.FAIL_RULE.split(".")[0] in (tl["test_echo"].description or ""),
   "a row tool's description includes the failed-tool rule")
ok(pl.get("ok") is True and pl.get("kind") == "echo" and pl["data"] == {"word": "rivia"},
   "a row tool round-trips over HTTP")
lt_names = {t["name"] for t in lt["tools"]}
ok(lt.get("ok") is True and "test_echo" in lt_names
   and not ({"app_places", "app_arrival", "app_pin_place", "app_open"} & lt_names),
   "list_tools (read only) round-trips, without the retired place tools")
ok(hs.get("ok") is True and hs.get("scheduling") == "removed" and "selftest_ok" not in hs,
   "hub_status round-trips and says scheduling is removed (its planner selftest with it)")
ok("restart_server" in admin_names and "restart_server" not in names, "restart_server stays on /hub/v1/mcp only")
ADMIN_EXPECTED = {"hub_status", "list_calls", "list_tools", "restart_server"}
ok(admin_names == ADMIN_EXPECTED, "tools/list on /hub/v1/mcp returns exactly the expected tools: %s" % sorted(admin_names))
ok(not [n for n in names | admin_names if "emotion" in n or "line" in n or "inject" in n],
   "Layer 1 live (Nov 26) added no tool on either door: the line is the route GET /phone/v1/emotion/line")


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


st_, body_ = _get("/phone/v1/emotion/line", APP_TOKEN)
ok(st_ == 200 and set(body_) == {"ok", "line", "shadow", "style", "caution", "permissions"} and body_["shadow"] is False,
   "the real server serves GET /phone/v1/emotion/line on the app door: %s" % json.dumps(body_))
ok(_get("/phone/v1/emotion/line", ADMIN_TOKEN)[0] == 403 and _get("/phone/v1/emotion/line")[0] == 401,
   "and only to the app token (admin 403, none 401)")
# Refactor piece 4, PR A: the phone routes at the new and the old names, and the old-door log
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


import re as _re
OLD_LOG = os.path.join(TMP, "rivia", "logs", "old-doors.log")


def _old_log():
    try:
        return open(OLD_LOG).read().splitlines()
    except OSError:
        return []


before = len(_old_log())
for new in ("/phone/v1/emotion", "/phone/v1/trust", "/phone/v1/progress", "/phone/v1/reading", "/phone/v1/style",
            "/phone/v1/appraisal", "/phone/v1/toggles", "/phone/v1/memory"):
    ok(_get(new, APP_TOKEN)[0] == 200 and _get(new, ADMIN_TOKEN)[0] == 403 and _get(new)[0] == 401,
       "GET %s: app token 200, admin token 403, none 401" % new)
ok(len(_old_log()) == before, "calls on the new phone names add nothing to the old-door log")
for new in ("/phone/v1/emotion", "/phone/v1/trust", "/phone/v1/progress", "/phone/v1/reading", "/phone/v1/style",
            "/phone/v1/appraisal", "/phone/v1/toggles", "/phone/v1/memory", "/phone/v1/emotion/line"):
    old = "/app/" + new[len("/phone/v1/"):]
    a, b = _get(new, APP_TOKEN), _get(old, APP_TOKEN)
    ok(a[0] == b[0] == 200 and (new.endswith(("/line", "/toggles", "/memory")) or a[1].keys() == b[1].keys()),
       "until PR B %s answers the same as %s" % (old, new))
ok(_get("/app/trust", ADMIN_TOKEN)[0] == 403 and _get("/app/trust")[0] == 401, "and the old names keep the token rule")
ok(_get("/hub/v1/mcp", APP_TOKEN)[0] == 403 and _get("/rivia/v1/mcp", ADMIN_TOKEN)[0] == 403
   and _get("/phone/v1/trust", ADMIN_TOKEN)[0] == 403 and _post("/hub/v1/mcp", APP_TOKEN) == 403
   and _post("/rivia/v1/mcp", ADMIN_TOKEN) == 403 and _post("/phone/v1/trust/words", ADMIN_TOKEN) == 403
   and _post("/admin/mcp", APP_TOKEN) == 403 and _post("/app/mcp", ADMIN_TOKEN) == 403,
   "the app token is refused on /hub/ and /admin/, the admin token on /rivia/, /phone/ and /app/ (403)")
ok(_post("/phone/v1/unlock", APP_TOKEN) == 404 and _post("/phone/v1/mcp", APP_TOKEN) == 404
   and _post("/rivia/v1/unlock", APP_TOKEN) == 404 and _post("/mcp", APP_TOKEN) == 404, "nothing else answers: 404")
ok(_post("/phone/v1/login", None, b"{}") != 404 and _post("/phone/v1/login", None, b"{}") != 401,
   "POST /phone/v1/login is open (no bearer) and is a real route (its sign-in is tested in test_app_login.py)")
ok(_post("/app/login", None, b"{}") != 404 and _post("/app/login", None, b"{}") != 401, "the old POST /app/login is open until PR B")
lines = _old_log()[before:]
shape = _re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d old-door [A-Z]+ /(app|admin)/\S* (\d{3}|-)$")
ok(lines and all(shape.match(l_) for l_ in lines), "every call on an old name left one line in the old-door log: %d lines" % len(lines))
ok(any(" GET /app/trust 200" in l_ for l_ in lines) and any(" POST /app/mcp 403" in l_ for l_ in lines)
   and any(" POST /app/login " in l_ for l_ in lines) and any(" GET /app/emotion/line 200" in l_ for l_ in lines),
   "with the method, the path and the answer: %s" % lines[:3])
ok(not [l_ for l_ in _old_log() if "/phone/" in l_ or "/rivia/" in l_ or "/hub/" in l_], "the new names never appear in it")
calls = tools.list_call_rows(limit=50)
echo = [c_ for c_ in calls if c_["tool"] == "test_echo"]
ok(echo and echo[0]["action"] == "test.echo" and echo[0]["ok"] is True and echo[0]["ms"] is not None
   and all(c_["door"] == "app" for c_ in calls), "the calls land in core.db's call log, with their ms")
server.should_exit = True
print("\nCORE SPLIT PASS")
