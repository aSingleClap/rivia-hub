"""The core split, after scheduling and places were deleted (refactor piece 2, Dec 6): core.db still migrates
once from a pre-split scheduler.db, no module imports the deleted code, and the doors on a real test server.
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


# ── 1. the migration out of a pre-split scheduler.db ──
LEGACY = os.path.join(TMP, "legacy")
os.makedirs(LEGACY)
src = sqlite3.connect(os.path.join(LEGACY, "scheduler.db"))
src.executescript("""
create table rides(ride_id text primary key, day text, from_place text, to_place text, departed text, arrived text,
    left_local text, arrived_local text, minutes real, used integer, note text, distance_km real, avg_kmh real,
    polyline text, logged text);
create table meta(key text primary key, value text);
create table settings(key text primary key, value text not null, updated text not null, change_id text);
create table overrides(day text not null, key text not null, value text not null, created text not null,
    change_id text, primary key (day, key));
create table changes(change_id text primary key, created text not null, door text, kind text, scope text, day text,
    key text, old text, new text, preview text, status text, decided text, reason text, request_id text);
create table tools(name text not null, door text not null, action text not null, preset text not null default '{}',
    description text not null, model integer not null default 1, enabled integer not null default 1,
    updated text not null, primary key (door, name));
create table calls(ts text not null, door text not null, tool text not null, action text not null, ok integer not null,
    code text, ms integer not null);
""")
for i, (a, b, m) in enumerate((("home", "farm", 5.0), ("farm", "gym", 19.0), ("gym", "hmc", 6.0))):
    src.execute("insert into rides values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ("r%d" % i, "2026-11-16", a, b, "2026-11-16T09:00:00-05:00", "2026-11-16T09:10:00-05:00",
                 "9:00 AM", "9:10 AM", m, 1, "", None, None, None, "2026-11-16T09:10:01-05:00"))
for k, v in (("change", "5"), ("created", "2026-11-15T02:36:15-05:00"), ("last_arrival", '{"place":"home","title":"","time":"2026-11-16T23:48:00-05:00"}'),
             ("ride_excluded.r9", '{"used":true,"note":""}'), ("gcal_rivia_id", "cal-1"), ("selftest", '{"ok":true}'),
             ("drive_file_id", "legacy-file"), ("morning_rundown_date", "2026-11-17")):
    src.execute("insert into meta values(?,?)", (k, v))
for k, v in (("place.home.pin", '{"lat":40.2,"lng":-76.72}'), ("place.home.radius_m", "60"),
             ("geofence_radius_meters", "150"), ("ride_estimate.farm_pf", "17"), ("workout_minutes", "120")):
    src.execute("insert into settings values(?,?,?,?)", (k, v, "2026-11-15T07:55:11-05:00", None))
src.execute("insert into overrides values('2026-11-20','farm_minutes','30','2026-11-19T10:00:00-05:00',NULL)")
for i in range(4):
    src.execute("insert into changes(change_id, created, door, kind, key, new, status) values(?,?,?,?,?,?,?)",
                ("chg_%d" % i, "2026-11-15T09:0%d:00-05:00" % i, "termux", "setting", "place.home.pin", "1", "applied"))
src.execute("insert into tools values('app_places','app','sched.places','{}','old text',0,1,'2026-11-15')")
src.execute("insert into tools values('ride_time','app','sched.ride_time','{}','old text',1,1,'2026-11-15')")
for i in range(3):
    src.execute("insert into calls values(?,?,?,?,?,?,?)", ("2026-11-16T10:0%d:00-05:00" % i, "app", "app_arrival",
                                                             "sched.arrival", 1, None, 300))
src.commit()
src.close()

MIGRATE = """
import json, sqlite3, rivia_store as store, rivia_tools as tools
con = tools.open_db()
out = {"report": store.migration_report(con),
       "tables": {t: con.execute("select count(*) from %s" % t).fetchone()[0] for t in ("tools", "calls")}}
con.close()
if __import__("os").path.exists(store.scheduler_db_path()):
    old = sqlite3.connect(store.scheduler_db_path())
    out["old"] = {t: old.execute("select count(*) from %s" % t).fetchone()[0]
                  for t in ("rides", "meta", "settings", "overrides", "changes", "tools", "calls")}
print(json.dumps(out))
"""
r = run_py(MIGRATE, LEGACY)
ok(r.returncode == 0, "core.db opens on a pre-split scheduler.db (an old backup restored)")
m1 = json.loads(r.stdout.strip().splitlines()[-1])
ok(m1["report"]["source"] == "scheduler.db" and m1["report"]["counts"] == {"tools": 2, "calls": 3}
   and m1["tables"]["calls"] == 3, "core.db took the 2 tool rows and the 3 calls")
ok(m1["tables"]["tools"] == 0, "and dropped both tool rows at once: ride_time and app_places are retired")
ok(m1["old"] == {"rides": 3, "meta": 8, "settings": 5, "overrides": 1, "changes": 4, "tools": 2, "calls": 3},
   "scheduler.db itself is left exactly as it was (nothing deleted)")
r = run_py(MIGRATE, LEGACY)
m2 = json.loads(r.stdout.strip().splitlines()[-1])
ok(m2["tables"]["calls"] == 3 and m2["report"]["at"] == m1["report"]["at"], "a second open copies nothing again")
r = run_py(MIGRATE, os.path.join(TMP, "fresh"))
mf = json.loads(r.stdout.strip().splitlines()[-1])
ok(r.returncode == 0 and mf["report"]["source"] == "none" and "old" not in mf,
   "without scheduler.db (the tablet since install 5) core.db starts empty and none is created")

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

# ── 5. a test instance on another port: tools/list on /app/mcp, and app tools round-trip ──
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
    async with Client("http://127.0.0.1:%d/app/mcp" % PORT, auth=APP_TOKEN) as c:
        names = {t.name for t in await c.list_tools()}
        tl = {t.name: t for t in await c.list_tools()}
        pl = (await c.call_tool("test_echo", {"word": "rivia"}, raise_on_error=False)).structured_content or {}
        lt = (await c.call_tool("list_tools", {}, raise_on_error=False)).structured_content or {}
        hs = (await c.call_tool("hub_status", {}, raise_on_error=False)).structured_content or {}
    async with Client("http://127.0.0.1:%d/admin/mcp" % PORT, auth=ADMIN_TOKEN) as c:
        admin_names = {t.name for t in await c.list_tools()}
    return names, tl, pl, lt, hs, admin_names


names, tl, pl, lt, hs, admin_names = asyncio.run(over_http())
ok(names == EXPECTED, "tools/list on /app/mcp returns exactly the expected tools: %s" % sorted(names))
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
ok("restart_server" in admin_names and "restart_server" not in names, "restart_server stays on /admin/mcp only")
ADMIN_EXPECTED = {"hub_status", "list_calls", "list_tools", "restart_server"}
ok(admin_names == ADMIN_EXPECTED, "tools/list on /admin/mcp returns exactly the expected tools: %s" % sorted(admin_names))
ok(not [n for n in names | admin_names if "emotion" in n or "line" in n or "inject" in n],
   "Layer 1 live (Nov 26) added no tool on either door: the line is the route GET /app/emotion/line")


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


st_, body_ = _get("/app/emotion/line", APP_TOKEN)
ok(st_ == 200 and set(body_) == {"ok", "line", "shadow", "style", "caution", "permissions"} and body_["shadow"] is False,
   "the real server serves GET /app/emotion/line on the app door: %s" % json.dumps(body_))
ok(_get("/app/emotion/line", ADMIN_TOKEN)[0] == 403 and _get("/app/emotion/line")[0] == 401,
   "and only to the app token (admin 403, none 401)")
calls = tools.list_call_rows(limit=50)
echo = [c_ for c_ in calls if c_["tool"] == "test_echo"]
ok(echo and echo[0]["action"] == "test.echo" and echo[0]["ok"] is True and echo[0]["ms"] is not None
   and all(c_["door"] == "app" for c_ in calls), "the calls land in core.db's call log, with their ms")
server.should_exit = True
print("\nCORE SPLIT PASS")
