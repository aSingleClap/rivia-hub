"""The app's emotion button (Step 1.5): /phone/v1/screens/emotion and /phone/v1/settings/emotion are plain HTTP routes
behind the app token, never MCP tools, so Gemini's tool list can't contain them. Checks:
  1. in the code: no module that registers MCP tools imports the emotion modules, the button module
     registers no tool, and only it writes as door "app_button"
  2. over real HTTP through rivia_auth's bearer gate: app token reads, sets and nudges (logged as
     app_button, cause manual), clamps, refuses bad input without touching the state; admin token 403,
     no token 401; /rivia/v1/mcp still reaches the MCP mount; build_app refuses a route outside the doors
  3. on the tablet (needs fastmcp): the live /rivia/v1/mcp tools/list, the list the app hands Gemini, has no
     emotion tool, and the real server answers /phone/v1/screens/emotion and /phone/v1/turn/context
Needs the rivia-hub tablet files with rivia_server_auth.patch applied. Throwaway dirs and secrets.
    python test_emotion_app.py
"""
import ast, asyncio, json, os, secrets, socket, sys, tempfile, threading, time, urllib.error, urllib.request

import _paths  # tests/_paths.py: the one place tests learn where the code is
_paths.add_code_to_path()
TMP = tempfile.mkdtemp()
DOT = os.path.join(TMP, "dot")
os.makedirs(DOT, mode=0o700)
os.environ.update(RIVIA_DIR=os.path.join(TMP, "rivia"), RIVIA_HOME=os.path.join(TMP, "rivia"), RIVIA_DOTDIR=DOT,
                  RIVIA_DB=os.path.join(TMP, "auth.db"), HOME=TMP, RIVIA_JWT_KEY=secrets.token_hex(32),
                  RIVIA_ADMIN_TOKEN_PATH=os.path.join(DOT, "admin.token"),
                  RIVIA_SIGNIN_CHECK="0", RIVIA_GOOGLE_TOKEN_PATH=os.path.join(DOT, "google_token.json"))

import uvicorn  # noqa: E402
from starlette.applications import Starlette  # noqa: E402
from starlette.responses import PlainTextResponse  # noqa: E402
from starlette.routing import Route  # noqa: E402

import rivia_auth as ra  # noqa: E402
import rivia_server as rsw  # noqa: E402  (its route wrapper marks each turn private or not)
import rivia_emotion as emo  # noqa: E402
# Step 2 (2.9 merge): decay is on, so the state moves between two reads a second apart, and a nudge starts
# from the faded value. Every check in this file is about Step 1 behaviour (storing, clamping, the log, the
# label, the doors), which assumes no time passes, so the clock is stopped for this file. Nothing else
# changes. Decay is tested in test_decay.py and test_step2_acceptance.py.
import rivia_time as _rt  # noqa: E402
_STOPPED = _rt.now_s()
_rt.now_s = lambda: _STOPPED
import rivia_emotion_app as eapp  # noqa: E402
import rivia_turn_app as turn_app  # noqa: E402

failed = 0


def ok(cond, label):
    global failed
    print(("  ok · " if cond else "FAIL · ") + label)
    failed += not cond


# ── 1. in the code ──
print("1. in the code")
EMOTION_MODULES = {"rivia_emotion", "rivia_emotion_app"}  # the injection line has its own check in test_inject.py
TOOL_MODULES = {"rivia_tools", "rivia_admin", "rivia_battery", "rivia_gcal", "rivia_google", "rivia_store"}


def imports(path):
    tree = ast.parse(open(path).read())
    out = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            out |= {a.name for a in n.names}
        elif isinstance(n, ast.ImportFrom) and n.module:
            out.add(n.module)
    return out, tree


present = [m for m in sorted(TOOL_MODULES)
           if (m + ".py") in {os.path.basename(p) for p in _paths.code_files()}]  # code_files() raises under 50
ok(len(present) == len(TOOL_MODULES), "every tool-registering module is here to check (%d)" % len(present))
leaks = [m for m in present if imports(_paths.src(m + ".py"))[0] & EMOTION_MODULES]
ok(not leaks, "no tool-registering module imports the emotion code%s" % (": " + ", ".join(leaks) if leaks else ""))
mods, tree = imports(_paths.src("rivia_emotion_app.py"))
calls = {n.func.attr for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
ok("tool" not in calls and not {m for m in mods if m.startswith(("fastmcp", "mcp", "rivia_tools"))},
   "the button module registers no MCP tool and doesn't touch the tool table")


def writes_button(tree):
    writers = {"write", "nudge", "set", "set_anchor", "end_test", "_apply"}
    modules, direct, doors = set(), set(), set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(a.asname or a.name for a in node.names if a.name == "rivia_emotion")
        elif isinstance(node, ast.ImportFrom) and node.module == "rivia_emotion":
            direct.update(a.asname or a.name for a in node.names if a.name in writers)
        elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant) and node.value.value == "app_button":
            doors.update(t.id for t in node.targets if isinstance(t, ast.Name))
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call):
            continue
        f = call.func
        if not ((isinstance(f, ast.Name) and f.id in direct) or
                (isinstance(f, ast.Attribute) and f.attr in writers and
                 isinstance(f.value, ast.Name) and f.value.id in modules)):
            continue
        for kw in call.keywords:
            v = kw.value
            if kw.arg == "door" and ((isinstance(v, ast.Constant) and v.value == "app_button") or
                                     (isinstance(v, ast.Name) and v.id in doors)):
                return True
    return False


sample = 'import rivia_emotion as emotion\nemotion.read()\ntoggles.set_switch("l7.10", False, door="app_button")'
ok(not writes_button(ast.parse(sample)), "reading mood alongside a button toggle is safe")
ok(writes_button(ast.parse(sample + '\nemotion.write(0, 0, 0, cause="test", door="app_button")',
                           filename="rivia_reading.py")), "a button write in reading would be caught")
code = _paths.code_files()  # raises if it finds fewer than 50 files
users = [os.path.basename(p) for p in code if str(p).endswith(".py") and not os.path.basename(p).startswith("test_")
         and writes_button(imports(p)[1])]
ok(users == ["rivia_emotion_app.py"], "only rivia_emotion_app.py writes emotion as app_button (%s)" % users)
server_src = open(_paths.src("rivia_server.py")).read()
ok("emotion_routes()" in server_src and "extra_routes=phone" in server_src and "app_mcp.tool" not in server_src,
   "rivia_server hands the button to build_app as a route, not to app_mcp")

# ── 2. over real HTTP ──
print("2. over HTTP, through the bearer gate")


def standin_mcp():
    async def mcp(request):
        return PlainTextResponse("mcp mount")
    return Starlette(routes=[Route("/mcp", mcp, methods=["GET", "POST"])])


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def serve(app):
    port = free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.05)
    return server, "http://127.0.0.1:%d" % port


def http(base, path, token=None, body=None, method=None, raw=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(base + path, data=data, method=method or ("POST" if data is not None else "GET"))
    if token:
        req.add_header("authorization", "Bearer " + token)
    if data is not None:
        req.add_header("content-type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            text = r.read().decode()
            status = r.status
    except urllib.error.HTTPError as e:
        text, status = e.read().decode(), e.code
    try:
        return status, json.loads(text)
    except ValueError:
        return status, text


server, BASE = serve(ra.build_app(app_mcp=standin_mcp(), admin_mcp=standin_mcp(),
                                  extra_routes=eapp.routes() + [rsw._logged_route(r) for r in turn_app.routes()]))
ok(server.started, "test server started")
APP = ra.mint_door_token("app", 1)["token"]
ADMIN = ra.mint_door_token("admin", 1)["token"]

st, r = http(BASE, "/phone/v1/screens/emotion", APP)
ok(st == 200 and r["state"]["label"] == "neutral" and (r["state"]["v"], r["state"]["a"], r["state"]["d"]) == (0, 0, 0),
   "GET with the app token: neutral at 0, 0, 0")
ok(http(BASE, "/phone/v1/screens/emotion")[0] == 401, "no token: 401")
ok(http(BASE, "/phone/v1/screens/emotion", ADMIN)[0] == 403, "admin token: 403 (wrong door)")
ok(http(BASE, "/phone/v1/settings/emotion", "x.y.z", {"nudge": {"dv": 0.5}})[0] == 401, "bad token can't write: 401")
ok(emo.read()["v"] == 0, "refused calls left the state alone")

anger = emo.REFERENCE_POINTS["anger"]
st, r = http(BASE, "/phone/v1/settings/emotion", APP, {"set": dict(zip("vad", anger)), "note": " button test "})
ok(st == 200 and r["new"]["label"] == "anger" and r["clamped"] == [], "set to anger's coordinates reads anger")
log = emo.history(1)[0]
ok(log["door"] == "app_button" and log["cause"] == "manual" and log["note"] == "button test",
   "logged as door app_button, cause manual, note in its own field (trimmed)")

st, r = http(BASE, "/phone/v1/settings/emotion", APP, {"nudge": {"dv": -1, "dd": 0.1}})
ok(st == 200 and r["new"]["v"] == -1 and r["clamped"] == ["v"], "a nudge past -1 stops at -1 and says so")
ok(emo.history(1)[0]["cause"] == "manual", "no note: cause is just manual")

before, n_log = emo.read(), len(emo.history(1000))
bad = [
    ("empty body", None, b""),
    ("not JSON", None, b"{nope"),
    ("both set and nudge", {"set": {"v": 0, "a": 0, "d": 0}, "nudge": {"dv": 1}}, None),
    ("neither", {"note": "hi"}, None),
    ("unknown key", {"nudge": {"dv": 0.1}, "door": "admin"}, None),
    ("set missing d", {"set": {"v": 0, "a": 0}}, None),
    ("set with an extra axis", {"set": {"v": 0, "a": 0, "d": 0, "x": 1}}, None),
    ("text as a number", {"nudge": {"dv": "0.5"}}, None),
    ("all-zero nudge", {"nudge": {}}, None),
    ("note not text", {"nudge": {"dv": 0.1}, "note": 5}, None),
    ("note too long", {"nudge": {"dv": 0.1}, "note": "x" * 201}, None),
    ("a list", [1, 2, 3], None),
]
codes = {}
for name, body, raw in bad:
    st, r = http(BASE, "/phone/v1/settings/emotion", APP, body, method="POST", raw=raw)
    codes[name] = st
ok(all(st == 400 for st in codes.values()), "bad input is 400 (%s)" % ", ".join("%s %s" % kv for kv in codes.items()))
ok(http(BASE, "/phone/v1/settings/emotion", APP, raw=b"x" * 3000, method="POST")[0] == 413, "oversized body: 413")
ok(emo.read() == before and len(emo.history(1000)) == n_log, "every refusal left the state and the log alone")
ok(all(http(BASE, "/phone/v1/screens/emotion", APP, method=m, raw=b"")[0] == 405 for m in ("POST", "DELETE", "PUT", "PATCH")),
   "screens/emotion POST, DELETE, PUT, PATCH: 405, none falls through to the MCP mount")
ok(all(http(BASE, "/phone/v1/settings/emotion", APP, method=m, raw=(b"" if m != "GET" else None))[0] == 405
       for m in ("GET", "DELETE", "PUT", "PATCH")),
   "settings/emotion GET, DELETE, PUT, PATCH: 405, none falls through to the MCP mount")

ok(http(BASE, "/rivia/v1/mcp", APP, raw=b"{}", method="POST") == (200, "mcp mount"), "/rivia/v1/mcp still reaches the MCP mount")
for path in ("/emotion", "/phone/v1/login", "/health/emotion"):
    try:
        ra.build_app(extra_routes=[Route(path, eapp.screen)])
        refused = False
    except SystemExit:
        refused = True
    ok(refused, "build_app refuses an extra route at %s" % path)

# ── 2b. GET /phone/v1/turn/context: the injection line half (Layer 1 live, Nov 26; piece 6/7) ──
print("2b. GET /phone/v1/turn/context (injection line half)")
import rivia_inject as inj  # noqa: E402
import rivia_toggles as tg  # noqa: E402


def inject_rows():
    import sqlite3
    c = sqlite3.connect(os.path.join(os.environ["RIVIA_DIR"], "emotion.db"))
    try:
        return c.execute("select count(*) from inject_log").fetchone()[0]
    except sqlite3.OperationalError:
        return 0
    finally:
        c.close()


ok(http(BASE, "/phone/v1/turn/context")[0] == 401, "turn/context, no token: 401")
ok(http(BASE, "/phone/v1/turn/context", "x.y.z")[0] == 401, "turn/context, bad token: 401")
ok(http(BASE, "/phone/v1/turn/context", ADMIN)[0] == 403, "turn/context, admin token: 403 (wrong door)")
ok(all(http(BASE, "/phone/v1/turn/context", APP, method=m, raw=b"{}")[0] == 405 for m in ("POST", "PUT", "DELETE")),
   "turn/context is read-only: POST, PUT, DELETE 405, none falls through to the MCP mount")
emo.write(0, 0, 0, cause="line test", door="code")
n0 = inject_rows()
st, r = http(BASE, "/phone/v1/turn/context", APP)
ok(st == 200 and {k: r[k] for k in ("ok", "line", "shadow", "style", "caution", "permissions")} ==
   {"ok": True, "line": "Your mood right now: calm, nothing pulling at you.",
    "shadow": False, "style": "", "caution": "", "permissions": ""},
   "neutral: %s" % json.dumps(r))
ok(set(r) == {"ok", "line", "shadow", "style", "delivery", "caution", "permissions", "memory", "actions", "routine_notes_waiting", "talk", "approvals_waiting"} and isinstance(r["ok"], bool)
   and isinstance(r["line"], str) and isinstance(r["shadow"], bool) and isinstance(r["style"], str)
   and isinstance(r["actions"], list) and isinstance(r["routine_notes_waiting"], int),
   "shape: ok, line, shadow, style, caution, permissions, memory, actions, routine_notes_waiting, talk and approvals_waiting")
ok(inject_rows() == n0 + 1 and inj.recent(1)[0]["line"] == r["line"],
   "the call logged the calm line it returned")
emo.write(*(0.5 * x for x in emo.REFERENCE_POINTS["annoyance"]), cause="line test", door="code")
L_ = emo.read_all()
lab = emo.label(L_["emotion"]["v"], L_["emotion"]["a"], L_["emotion"]["d"],
                rest=(L_["baseline"]["v"], L_["baseline"]["a"], L_["baseline"]["d"]))
st, r = http(BASE, "/phone/v1/turn/context", APP)
want = "mood: %s, intensity %d of 4" % (lab["name"], inj.INTENSITY[lab["intensity"]])
ok(st == 200 and r["line"] == want and r["shadow"] is False and lab["name"] != "neutral",
   "a non-neutral mood: %r" % r["line"])
ok(http(BASE, "/phone/v1/screens/emotion", APP)[1]["state"]["label"] == lab["name"],
   "the line names what the app's dial shows")
ok(inject_rows() == n0 + 2 and inj.recent(1)[0]["line"] == want and inj.recent(1)[0]["shadow"] is False,
   "and logged that line, marked live")
tg.set_switch("l1", False, door="app_button", note="test")
try:
    st, r = http(BASE, "/phone/v1/turn/context", APP)
    ok(st == 200 and r["line"] == "" and r["shadow"] is False, "Layer 1 off: the line is empty")
    ok(inject_rows() == n0 + 3 and inj.recent(1)[0]["line"] == "", "and the row logs the empty line that went out")
finally:
    tg.set_switch("l1", True, door="app_button", note="test")
ok(http(BASE, "/phone/v1/turn/context", APP)[1]["line"] == want, "Layer 1 back on: the line again")
emo.write(0, 0, 0, cause="line test", door="code")
server.should_exit = True

# ── 3. the live tool list (tablet) ──
print("3. Gemini's tool list (live /rivia/v1/mcp)")
try:
    from fastmcp import Client
except ImportError:
    Client = None
    print("  SKIPPED: fastmcp isn't installed here; this part runs on the tablet")

if Client is not None:
    import rivia_server as rs
    import rivia_tools as tools
    tools.reset_install()
    server, BASE = serve(rs.public_app())
    ok(server.started, "real server started")
    APP = ra.mint_door_token("app", 1)["token"]
    ADMIN = ra.mint_door_token("admin", 1)["token"]

    async def listed(url, token):
        async with Client(url, auth=token) as c:
            return {t.name: (t.description or "") for t in await c.list_tools()}

    app_tools = asyncio.run(listed(BASE + "/rivia/v1/mcp", APP))
    admin_tools = asyncio.run(listed(BASE + "/hub/v1/mcp", ADMIN))
    words = ("emotion", "valence", "arousal", "dominance", "vad", "mood")
    hits = [n for n, d in app_tools.items() if any(w in (n + " " + d).lower() for w in words)]
    ok(len(app_tools) > 0, "app door lists its tools (%d)" % len(app_tools))
    ok(not hits, "no app-door tool is an emotion control%s" % (": " + ", ".join(hits) if hits else ""))
    ok(not [n for n in admin_tools if "emotion" in n], "no emotion tool on the admin door either")
    st, r = http(BASE, "/phone/v1/screens/emotion", APP)
    ok(st == 200 and r.get("ok"), "the real server answers GET /phone/v1/screens/emotion with the app token")
    st, r = http(BASE, "/phone/v1/turn/context", APP)
    ok(st == 200 and set(r) == {"ok", "line", "shadow", "style", "delivery", "caution", "permissions", "memory", "actions", "routine_notes_waiting", "talk", "approvals_waiting"},
       "and GET /phone/v1/turn/context")
    ok(http(BASE, "/phone/v1/turn/context", ADMIN)[0] == 403 and http(BASE, "/phone/v1/turn/context")[0] == 401,
       "the real server's turn/context route: admin 403, no token 401")
    ok(not [n for n in list(app_tools) + list(admin_tools) if "line" in n or "inject" in n],
       "no line or inject tool on either door")
    server.should_exit = True

print("PASS" if not failed else "FAILED: %d" % failed)
sys.exit(1 if failed else 0)
