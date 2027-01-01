"""Refactor piece 5 (tablet): GET /phone/v1/ping, safe resends, late copies, Layer 3 late_copy_min,
trust window (4 days past / 5 min future), and dream_upto closed day log.
Runs against throwaway RIVIA_DIR / temp dirs with fake Gemini HTTP; never touches ~/rivia or live code.
    python test_ping_resend.py
"""
import ast
import asyncio
import hashlib
import json
import os
import secrets
import socket
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

import _paths  # tests/_paths.py: the one place tests learn where the code is
_paths.add_code_to_path()
TMP = tempfile.mkdtemp()
DOT = os.path.join(TMP, "dot")
os.makedirs(DOT, mode=0o700)
RIVIA_DIR = os.path.join(TMP, "rivia")
os.makedirs(RIVIA_DIR, exist_ok=True)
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
    RIVIA_GOOGLE_TOKEN_PATH=os.path.join(DOT, "google_token.json"),
    RIVIA_NRC_LEXICON=os.path.join(TMP, "none.txt"),
    RIVIA_BODY_COLLECTOR="0",
    RIVIA_DREAM="0",
)
for _k in ("RIVIA_TRUST_KILL", "RIVIA_MEMORY_LOG"):
    os.environ.pop(_k, None)
os.environ["GEMINI_API_KEY"] = "test-key-not-real"

import uvicorn  # noqa: E402
from fastmcp import Client  # noqa: E402
from starlette.applications import Starlette  # noqa: E402
from starlette.responses import PlainTextResponse  # noqa: E402
from starlette.routing import Route  # noqa: E402

import baseline  # noqa: E402
import rivia_appraisal as ap  # noqa: E402
import rivia_appraisal_app as aapp  # noqa: E402
import rivia_appraisal_settings as aset  # noqa: E402
import rivia_auth as ra  # noqa: E402
import rivia_dream as dream  # noqa: E402
import rivia_emotion as emo  # noqa: E402
import rivia_expression as ex  # noqa: E402
import rivia_line_wait as line_wait  # noqa: E402
import rivia_memory as memory  # noqa: E402
import rivia_normal as normal  # noqa: E402
import rivia_phone_paths as pp  # noqa: E402
import rivia_ping_app as papp  # noqa: E402
import rivia_reading as rd  # noqa: E402
import rivia_satisfaction as sat  # noqa: E402
import rivia_server as rs  # noqa: E402
import rivia_store as store  # noqa: E402
import rivia_style as st_mod  # noqa: E402
import rivia_toggles as toggles  # noqa: E402
import rivia_tools as tools  # noqa: E402
import rivia_trust_app as tapp  # noqa: E402

COUNT = {"n": 0}


def ok(cond, label):
    assert cond, label
    COUNT["n"] += 1
    print("  ok ·", label)


def standin_mcp():
    async def mcp(request):
        return PlainTextResponse("mcp")
    return Starlette(routes=[Route("/mcp", mcp, methods=["GET", "POST"])])


def serve(app):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.05)
    assert server.started, "test server failed to start"
    return server, "http://127.0.0.1:%d" % port


def http(base, path, token=None, body=None, method=None, raw=None, content_type="application/json"):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(base + path, data=data, method=method or ("POST" if data is not None else "GET"))
    if token:
        req.add_header("authorization", "Bearer " + token)
    if data is not None:
        req.add_header("content-type", content_type)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            text, status = resp.read().decode(), resp.status
    except urllib.error.HTTPError as e:
        text, status = e.read().decode(), e.code
    try:
        return status, json.loads(text)
    except ValueError:
        return status, text


def wait_for(fn, timeout=5.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if fn():
            return True
        time.sleep(0.03)
    return False


def snapshot_files(root):
    out = {}
    if not os.path.isdir(root):
        return out
    for dirpath, _, filenames in os.walk(root):
        for fn in filenames:
            p = os.path.join(dirpath, fn)
            st_ = os.stat(p)
            out[os.path.relpath(p, root)] = (st_.st_size, hashlib.sha256(open(p, "rb").read()).hexdigest())
    return out


# Fake Gemini Flash HTTP (covers both Step 7/3 rating and Step 3.6 shadow rewording)
FLASH_CALLS = []
FLASH_DELAY = {"s": 0.0}
FLASH_LOCK = threading.Lock()
LONG_REPLY = ("I checked the gym list again and the closer one is open later on weekends, so that should be easier "
              "for you after the barn.")
REWORDED_REPLY = ("Checked the gym list again: the closer one is open later on weekends, so that should be easier "
                  "for you after the barn.")


def fake_http(method, url, body, api_key, timeout=120):
    if FLASH_DELAY["s"] > 0:
        time.sleep(FLASH_DELAY["s"])
    sys_instr = body.get("system_instruction", "")
    is_reword = "restyle one reply" in sys_instr.lower()
    with FLASH_LOCK:
        FLASH_CALLS.append({"kind": "reword" if is_reword else "read", "body": body})
    if is_reword:
        text = json.dumps({"text": REWORDED_REPLY})
    else:
        text = json.dumps({
            "valence": 2, "arousal": 1, "dominance": 1, "other_reading": False,
            "events": [{"event": "good_news", "strength": 2}],
        })
    return {
        "status": "completed",
        "outputs": [{"type": "text", "text": text}],
        "usage": {"total_input_tokens": 50, "total_output_tokens": 20},
    }


baseline.HTTP = fake_http
baseline.PACER = baseline.Pacer(0)
rd.CALENDAR = lambda a, b: []

APP = ra.mint_door_token("app", 1)["token"]
ADMIN = ra.mint_door_token("admin", 1)["token"]

# =============================================================================
print("1. GET /phone/v1/ping: commit reading, auth, methods, no DB writes, mounted routes, no MCP tools")
# =============================================================================
commit_dir = tempfile.mkdtemp()
missing_commit = os.path.join(commit_dir, "INSTALLED_COMMIT")
ok(papp.read_commit(missing_commit) == "unknown", "missing INSTALLED_COMMIT -> unknown")

valid_commit = os.path.join(commit_dir, "valid_commit")
with open(valid_commit, "w") as f:
    f.write("A1b2C3d4e5f6789012345678901234567890abcd\nsecond line ignored\n")
ok(papp.read_commit(valid_commit) == "a1b2c3d", "full hex sha -> first 7 chars lowercase")

nonhex_commit = os.path.join(commit_dir, "nonhex_commit")
with open(nonhex_commit, "w") as f:
    f.write("zzzzzzz123456\n")
ok(papp.read_commit(nonhex_commit) == "unknown", "non-hex INSTALLED_COMMIT -> unknown")

short_commit = os.path.join(commit_dir, "short_commit")
with open(short_commit, "w") as f:
    f.write("abc123\n")
ok(papp.read_commit(short_commit) == "unknown", "too-short INSTALLED_COMMIT (<7 chars) -> unknown")

empty_commit = os.path.join(commit_dir, "empty_commit")
with open(empty_commit, "w") as f:
    f.write("   \n")
ok(papp.read_commit(empty_commit) == "unknown", "empty INSTALLED_COMMIT -> unknown")
ok(papp.read_commit(commit_dir) == "unknown", "unreadable (directory) INSTALLED_COMMIT -> unknown")

# Isolated ping server with a known commit file AND subset of routes (proves dynamic routes + zero DB writes)
ping_srv, PING_BASE = serve(ra.build_app(
    app_mcp=standin_mcp(),
    admin_mcp=standin_mcp(),
    extra_routes=papp.routes(commit_path=valid_commit) + [Route("/phone/v1/custom_probe", lambda req: PlainTextResponse("ok"), methods=["GET"])],
))
# Remove the commit file AFTER start: server must have read it ONCE at start
os.remove(valid_commit)

ok(http(PING_BASE, "/phone/v1/ping")[0] == 401, "ping without token -> 401")
ok(http(PING_BASE, "/phone/v1/ping", ADMIN)[0] == 403, "ping with admin token -> 403")
ok(http(PING_BASE, "/phone/v1/ping", APP, body={}, method="POST")[0] == 405, "POST /phone/v1/ping -> 405")
ok(http(PING_BASE, "/phone/v1/ping", APP, method="DELETE")[0] == 405, "DELETE /phone/v1/ping -> 405")

before_files = snapshot_files(RIVIA_DIR)
before_auth = hashlib.sha256(open(os.environ["RIVIA_DB"], "rb").read()).hexdigest()
st1, p1 = http(PING_BASE, "/phone/v1/ping", APP)
time.sleep(0.02)
st2, p2 = http(PING_BASE, "/phone/v1/ping", APP)
after_files = snapshot_files(RIVIA_DIR)
after_auth = hashlib.sha256(open(os.environ["RIVIA_DB"], "rb").read()).hexdigest()

ok(st1 == 200 and st2 == 200, "GET /phone/v1/ping -> 200")
ok(set(p1) == {"ok", "server", "started_at", "switches", "routes", "late_copy_min", "tools_version", "tool_budgets",
               "approvals_waiting"} and p1["approvals_waiting"] == 0,
   "ping exact top-level keys: %r" % sorted(p1))
ok(p1["ok"] is True and isinstance(p1["server"], str) and isinstance(p1["started_at"], int)
   and isinstance(p1["switches"], dict) and isinstance(p1["routes"], list)
   and isinstance(p1["late_copy_min"], int) and not isinstance(p1["late_copy_min"], bool)
   and isinstance(p1["tools_version"], str) and len(p1["tools_version"]) >= 7
   and isinstance(p1["tool_budgets"], dict)
   and p1["tool_budgets"] == {
       "check_my_plan": 10, "check_myself": 10, "my_blueprints": 5, "my_recent_tool_use": 5, "my_routine_notes": 5, "my_mail_rules": 5, "set_mail_rule": 5, "my_talk_queue": 5, "checkin_evidence": 5,
       "my_triggers": 5, "suggest_trigger": 5, "add_trigger": 5, "my_followups": 5, "track_promise": 5, "close_followup": 5, "my_activity": 5, "hand_off": 5, "my_handoffs": 5, "my_notebooks": 5, "search_notebook": 10, "add_note": 5, "my_plugins": 5,
       "my_agent_jobs": 5, "request_agent_job": 10,
       "plugin_parts": 5, "my_plugin_drafts": 5, "change_plugin_draft": 5,
       "my_skills": 5, "my_tools": 5, "read_skill": 5, "request_blueprint": 10, "search_rules": 10, "suggest_rule": 5, "suggest_goal": 5,
   },
   "ping field types and piece 9 tool_budgets match spec")
ok(p1["server"] == "a1b2c3d" and p2["server"] == "a1b2c3d",
   "server sha read once at start (still reported after file deleted)")
ok(p1["started_at"] == p2["started_at"] and p1["started_at"] > 1_700_000_000_000,
   "started_at is epoch ms and stable across calls")
ok(p1["routes"] == ["/phone/v1/custom_probe", "/phone/v1/login", "/phone/v1/ping"],
   "routes come dynamically from mounted /phone/v1/ routes (sorted, unique, includes ping & login): %r" % p1["routes"])
ok(p1["late_copy_min"] == 30, "default late_copy_min is 30")
expected_sw = {sid: (toggles.states()[sid][0] in toggles.RUNS) for sid in toggles.SWITCHES}
ok(p1["switches"] == expected_sw and all(isinstance(v, bool) for v in p1["switches"].values()),
   "switches match rivia_toggles.states() (in RUNS -> true, else false)")
ok(before_files == after_files and before_auth == after_auth,
   "ping performs zero DB or file writes")
ping_srv.should_exit = True

# Full real server (rivia_server.public_app) checks: wired routes, call log, missing INSTALLED_COMMIT -> unknown, no new MCP tools
orig_commit_path = papp.COMMIT_PATH
papp.COMMIT_PATH = missing_commit
full_srv, BASE = serve(rs.public_app())
papp.COMMIT_PATH = orig_commit_path

st_f, pf = http(BASE, "/phone/v1/ping", APP)
ok(st_f == 200 and pf["ok"] is True and pf["server"] == "unknown",
   "full server without INSTALLED_COMMIT reports server='unknown'")
ok("/phone/v1/ping" in pf["routes"] and "/phone/v1/login" in pf["routes"]
   and "/phone/v1/turn/words" in pf["routes"] and "/phone/v1/turn/reply" in pf["routes"]
   and "/phone/v1/turn/image" in pf["routes"],
   "full server ping routes list includes ping, login and all mounted phone routes")
ok(len(pf["routes"]) == 81 and pf["routes"] == sorted({path for path, _, _ in pp.ROUTE_MAP}),
   "full server ping lists exactly the current phone route map")
ok(pf["routes"] == sorted(set(pf["routes"])) and all(r.startswith("/phone/v1/") for r in pf["routes"]),
   "full server ping routes are sorted, unique, /phone/v1/ paths only")

# Verify _logged_route(r, "app_ping", "route.ping") logged in core.db calls table
call_rows = tools.list_call_rows(limit=20)
ok(any(r["door"] == "app" and r["tool"] == "app_ping" and r["action"] == "route.ping" and r["ok"] for r in call_rows),
   "ping is logged in call log as app_ping / route.ping")
# Verify ping did NOT create or write body.db, emotion.db, today.db, or memory.db
for dbn in ("body.db", "emotion.db", "today.db", "memory.db"):
    ok(not os.path.exists(os.path.join(RIVIA_DIR, dbn)), "ping did not create %s" % dbn)

# Verify no new MCP tool on either MCP door (/rivia/v1/mcp and /hub/v1/mcp)
async def check_mcp_doors():
    async with Client(BASE + "/rivia/v1/mcp", auth=APP) as c_app:
        app_tools = {t.name for t in await c_app.list_tools()}
    async with Client(BASE + "/hub/v1/mcp", auth=ADMIN) as c_adm:
        adm_tools = {t.name for t in await c_adm.list_tools()}
    return app_tools, adm_tools

app_tools, adm_tools = asyncio.run(check_mcp_doors())
ok(not any("ping" in name for name in app_tools | adm_tools),
   "no ping tool on /rivia/v1/mcp or /hub/v1/mcp: app=%s hub=%s" % (sorted(app_tools), sorted(adm_tools)))

# AST check: rivia_ping_app never imports mcp/fastmcp/rivia_tools and never calls .tool()
ping_tree = ast.parse(open(_paths.src("rivia_ping_app.py")).read())
ping_mods = set()
for n in ast.walk(ping_tree):
    if isinstance(n, ast.Import):
        ping_mods |= {a.name for a in n.names}
    elif isinstance(n, ast.ImportFrom) and n.module:
        ping_mods.add(n.module)
ping_calls = {n.func.attr for n in ast.walk(ping_tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
ok("tool" not in ping_calls and not {m for m in ping_mods if m.startswith(("fastmcp", "mcp", "rivia_tools"))},
   "rivia_ping_app registers no MCP tool and imports no tool module")

# Turn on Day Log (l9) for the resend / late / dream_upto tests, and confirm ping reflects the toggle!
ok(pf["switches"]["l9"] is False and pf["switches"]["l9.recall"] is False and pf["switches"]["l9.dream"] is False,
   "with l9 off, l9 and its children (off_by_parent / off_by_env) are false in ping switches")
toggles.set_switch("l9", True, door="app_button", note="enable day log for tests")
st_sw, psw = http(BASE, "/phone/v1/ping", APP)
ok(st_sw == 200 and psw["switches"]["l9"] is True and psw["switches"]["l9.recall"] is True
   and psw["switches"]["l9.dream"] is False,
   "ping switches reflect toggling l9 on (l9.recall runs; l9.dream stays false due to RIVIA_DREAM=0)")

# Helpers to inspect DB state
def body_con():
    c = normal.db_open()
    rd.prepare(c)
    ap.prepare(c)
    ex.prepare(c)
    sat.prepare(c)
    st_mod.prepare(c)
    return c


def today_rows(kind=None):
    c = memory.today_open()
    try:
        if kind:
            return c.execute("select id, at, kind, message_id, text from events where kind = ? order by id", (kind,)).fetchall()
        return c.execute("select id, at, kind, message_id, text from events order by id").fetchall()
    finally:
        c.close()


def count_flash(kind=None):
    with FLASH_LOCK:
        if kind is None:
            return len(FLASH_CALLS)
        return sum(1 for x in FLASH_CALLS if x["kind"] == kind)


# Prime appraisal.tick() baseline so future ticks only inspect new rows
_c = body_con()
ap.tick(_c, now=time.time())
_c.close()

# =============================================================================
print("2. Resends of words, reply and image are harmless; edits still re-read")
# =============================================================================
now_ms = int(time.time() * 1000)

# 2a. Words copy: first send + resend after done + edit
f0 = count_flash("read")
st_, r1 = http(BASE, "/phone/v1/turn/words", APP, {
    "message_id": "w-resend-1",
    "text": "Thanks Rivia, I got great news at work today!",
    "sent_at": now_ms,
})
ok(st_ == 200 and set(r1) == {"ok", "counted", "heard", "saved"} and "late" not in r1 and r1["counted"],
   "words first send: 200 with unchanged shape")
ok(wait_for(lambda: count_flash("read") == f0 + 1 and line_wait.is_done("w-resend-1")),
   "words first send ran 1 Flash read and released mood line")
ok(wait_for(lambda: (lambda c_: (rd.message(c_, "w-resend-1")["flash_status"] == "ok", c_.close())[0])(body_con())),
   "words first send stored flash_status='ok'")

_c = body_con()
fb_first = _c.execute("select id, value from trust_feedback where source='words' and message_id='w-resend-1'").fetchall()
ev_first = _c.execute("select id, name from appraisal_events where message_id='w-resend-1'").fetchall()
st_first = _c.execute("select count(*) from style_log where message_id='w-resend-1'").fetchone()[0]
_c.close()
mood_after_first = emo.read()
ok(len(fb_first) == 1 and len(ev_first) == 1 and st_first == 1,
   "first words copy wrote 1 Step 6 row, 1 appraisal event, 1 Step 8 style row")
ok(len([r for r in today_rows("message") if r[3] == "w-resend-1"]) == 1,
   "first words copy wrote 1 day-log row")

# Run appraisal.tick() once after first send (should record the Step 6 praise once, or dedupe with Flash)
_c = body_con()
ap.tick(_c, now=time.time())
_c.close()
_c = body_con()
ev_after_tick1 = _c.execute("select count(*) from appraisal_events").fetchone()[0]
_c.close()
emo_log_before_resend = len(emo.history(50))

# Now RESEND exact same words copy
st_, r2 = http(BASE, "/phone/v1/turn/words", APP, {
    "message_id": "w-resend-1",
    "text": "Thanks Rivia, I got great news at work today!",
    "sent_at": now_ms,
})
ok(st_ == 200 and set(r2) == {"ok", "counted", "heard", "saved"} and r2["saved"]["id"] == r1["saved"]["id"],
   "words resend: 200 with same shape and kept existing Step 6 row id")
time.sleep(0.25)   # give background task time if it were going to run
_c = body_con()
ap.tick(_c, now=time.time())
fb_after = _c.execute("select id, value from trust_feedback where source='words' and message_id='w-resend-1'").fetchall()
ev_after_tick2 = _c.execute("select count(*) from appraisal_events").fetchone()[0]
st_after = _c.execute("select count(*) from style_log where message_id='w-resend-1'").fetchone()[0]
rm_status = rd.message(_c, "w-resend-1")["flash_status"]
_c.close()
ok(count_flash("read") == f0 + 1, "words resend triggered ZERO extra Flash calls")
ok(fb_after == fb_first, "words resend kept exactly 1 Step 6 row (same id)")
ok(ev_after_tick2 == ev_after_tick1 and len(emo.history(50)) == emo_log_before_resend,
   "words resend added no mood event and no mood move (even after appraisal.tick)")
ok(st_after == st_first and rm_status == "ok", "words resend skipped Step 7 and Step 8 (flash_status still ok)")
ok(len([r for r in today_rows("message") if r[3] == "w-resend-1"]) == 1,
   "words resend kept exactly 1 day-log row")

# 2b. Words copy resend WHILE Flash read is still UNDER WAY ('waiting')
FLASH_DELAY["s"] = 0.4
f_w = count_flash("read")
now_ms2 = int(time.time() * 1000)
st_a, _ = http(BASE, "/phone/v1/turn/words", APP, {
    "message_id": "w-inflight-1",
    "text": "I had a really good morning at the barn",
    "sent_at": now_ms2,
})
ok(st_a == 200 and wait_for(lambda: (lambda c_: (rd.message(c_, "w-inflight-1") is not None, c_.close())[0])(body_con())),
   "in-flight words copy stored as waiting")
st_b, _ = http(BASE, "/phone/v1/turn/words", APP, {
    "message_id": "w-inflight-1",
    "text": "I had a really good morning at the barn",
    "sent_at": now_ms2,
})
ok(st_b == 200, "in-flight resend answered 200")
ok(wait_for(lambda: (lambda c_: (rd.message(c_, "w-inflight-1")["flash_status"] == "ok", c_.close())[0])(body_con())),
   "first in-flight Flash read finished")
time.sleep(0.5)
FLASH_DELAY["s"] = 0.0
ok(count_flash("read") == f_w + 1, "in-flight words resend did NOT start a second Flash read")

# 2c. Words copy EDIT (same message_id, different text) STILL re-reads!
f_ed = count_flash("read")
st_e, r_e = http(BASE, "/phone/v1/turn/words", APP, {
    "message_id": "w-resend-1",
    "text": "Actually Rivia that's wrong, let me fix it",
    "sent_at": now_ms,
})
ok(st_e == 200 and r_e["counted"] and r_e["saved"]["value"] == -1.0, "edited words copy updated Step 6 verdict")
ok(wait_for(lambda: count_flash("read") == f_ed + 1), "edited words copy re-ran the Flash read")
ok(wait_for(lambda: (lambda c_: (rd.message(c_, "w-resend-1")["flash_status"] == "ok", c_.close())[0])(body_con())),
   "edited words copy finished Flash read")
edited_day = [r for r in today_rows("message") if r[3] == "w-resend-1"]
ok(len(edited_day) == 1 and "wrong" in edited_day[0][4], "edited words copy updated day-log row in place (still 1 row)")

# 2d. Reply copy resend: skips shadow rewording and model call; 1 day-log row; edit still rewords
rw0 = count_flash("reword")
st_r1, rr1 = http(BASE, "/phone/v1/turn/reply", APP, {
    "message_id": "rep-resend-1",
    "text": LONG_REPLY,
    "at": now_ms,
    "tool_only": False,
})
ok(st_r1 == 200 and set(rr1) == {"ok", "kept", "outcome"} and rr1["outcome"] == "waiting",
   "reply first send: 200 with unchanged shape")
ok(wait_for(lambda: count_flash("reword") == rw0 + 1), "reply first send ran 1 reword Flash call")
ok(wait_for(lambda: (lambda c_: ((ex.row(c_, "rep-resend-1") or {}).get("outcome") == "passed", c_.close())[0])(body_con())),
   "reply first send stored outcome='passed'")

# Resend same reply
st_r2, rr2 = http(BASE, "/phone/v1/turn/reply", APP, {
    "message_id": "rep-resend-1",
    "text": LONG_REPLY,
    "at": now_ms,
    "tool_only": False,
})
ok(st_r2 == 200 and set(rr2) == {"ok", "kept", "outcome"} and rr2["outcome"] == "passed",
   "reply resend: 200 with unchanged shape and preserved outcome")
time.sleep(0.25)
ok(count_flash("reword") == rw0 + 1, "reply resend triggered ZERO extra Flash reword calls")
ok(len([r for r in today_rows("reply") if r[3] == "rep-resend-1"]) == 1,
   "reply resend kept exactly 1 day-log row")

# Reply edit (same message_id, different text) still re-runs rewording
edited_reply = LONG_REPLY + " Also the parking lot on the east side stays lit until midnight."
st_re, rre = http(BASE, "/phone/v1/turn/reply", APP, {
    "message_id": "rep-resend-1",
    "text": edited_reply,
    "at": now_ms,
    "tool_only": False,
})
ok(st_re == 200 and rre["outcome"] == "waiting", "edited reply re-queued for rewording")
ok(wait_for(lambda: count_flash("reword") == rw0 + 2), "edited reply ran a new reword Flash call")
ok(wait_for(lambda: (lambda c_: ((ex.row(c_, "rep-resend-1") or {}).get("outcome") != "waiting", c_.close())[0])(body_con())),
   "edited reply finished rewording")

# Reply resend while in-flight
FLASH_DELAY["s"] = 0.4
rw_if = count_flash("reword")
long_reply_2 = LONG_REPLY + " Let me know if you want to head over earlier."
st_ra, _ = http(BASE, "/phone/v1/turn/reply", APP, {
    "message_id": "rep-inflight-1",
    "text": long_reply_2,
    "at": now_ms + 1000,
    "tool_only": False,
})
st_rb, _ = http(BASE, "/phone/v1/turn/reply", APP, {
    "message_id": "rep-inflight-1",
    "text": long_reply_2,
    "at": now_ms + 1000,
    "tool_only": False,
})
ok(st_ra == 200 and st_rb == 200, "in-flight reply sends answered 200")
ok(wait_for(lambda: (lambda c_: ((ex.row(c_, "rep-inflight-1") or {}).get("outcome") == "passed", c_.close())[0])(body_con())),
   "in-flight reply rewording finished")
time.sleep(0.5)
FLASH_DELAY["s"] = 0.0
ok(count_flash("reword") == rw_if + 1, "in-flight reply resend triggered ZERO extra Flash reword calls")

# 2e. Image resend: adds no second day-log event
JPEG = b"\xff\xd8\xff\xe0" + b"test-photo-resend-bytes" * 10
st_i1, ri1 = http(BASE, "/phone/v1/turn/image?message_id=img-msg-1&at=%d" % now_ms, APP,
                  raw=JPEG, content_type="image/jpeg")
st_i2, ri2 = http(BASE, "/phone/v1/turn/image?message_id=img-msg-1&at=%d" % now_ms, APP,
                  raw=JPEG, content_type="image/jpeg")
ok(st_i1 == 200 and ri1["kept"] and ri1["new"] is True, "first photo saved")
ok(st_i2 == 200 and ri2["kept"] and ri2["new"] is False and ri2["file"] == ri1["file"],
   "photo resend: 200, kept=True, new=False")
img_events = today_rows("image")
ok(len(img_events) == 1, "photo resend added no second day-log event")

# =============================================================================
print("3. Late words copy, missing sent_at, and Layer 3 late_copy_min setting")
# =============================================================================
# 3a. Late words copy (45 minutes old with default 30 min limit)
f_late = count_flash("read")
_c = body_con()
ap.tick(_c, now=time.time())
ev_before_late = _c.execute("select count(*) from appraisal_events").fetchone()[0]
_c.close()
emo_before_late = len(emo.history(50))

late_sent_ms = int((time.time() - 45 * 60) * 1000)
st_l, rl = http(BASE, "/phone/v1/turn/words", APP, {
    "message_id": "w-late-1",
    "text": "Thanks Rivia, that really helped!",
    "sent_at": late_sent_ms,
})
ok(st_l == 200 and set(rl) == {"ok", "counted", "heard", "saved"} and "late" not in rl and rl["counted"],
   "late words copy: 200, Step 6 counted, exact same shape (no 'late' key)")
ok(line_wait.is_done("w-late-1"), "late words copy released waiting mood line immediately")
time.sleep(0.25)
_c = body_con()
ap.tick(_c, now=time.time())
ev_after_late = _c.execute("select count(*) from appraisal_events").fetchone()[0]
fb_late = _c.execute("select id, late from trust_feedback where source='words' and message_id='w-late-1'").fetchall()
rm_late = rd.message(_c, "w-late-1")
_c.close()
ok(count_flash("read") == f_late, "late words copy ran ZERO Flash calls")
ok(rm_late is None, "late words copy did not run Step 7 read")
ok(len(fb_late) == 1 and fb_late[0][1] == 1, "late words copy counted in Step 6 (marked late internally)")
ok(ev_after_late == ev_before_late and len(emo.history(50)) == emo_before_late,
   "late words copy created no appraisal event and no mood move (even after appraisal.tick)")
ok(len([r for r in today_rows("message") if r[3] == "w-late-1"]) == 1,
   "late words copy was logged in today.db")

# 3b. Missing sent_at is treated as on time
f_no = count_flash("read")
st_no, r_no = http(BASE, "/phone/v1/turn/words", APP, {
    "message_id": "w-nosent-1",
    "text": "Old app build message without sent_at",
})
ok(st_no == 200 and wait_for(lambda: count_flash("read") == f_no + 1),
   "missing sent_at is treated as on time and runs Flash")

# 3c. Layer 3 adjustable value events.late_copy_min
st_ap, ap_card = http(BASE, "/phone/v1/screens/appraisal", APP)
p31 = next(p for p in ap_card["layers"][0]["pieces"] if p["piece"] == "3.1")
lcm_row = next((s_ for s_ in p31["settings"] if s_["path"] == "events.late_copy_min"), None)
ok(st_ap == 200 and lcm_row is not None and lcm_row["code"] == 30 and lcm_row["value"] == 30
   and lcm_row["min"] == 5 and lcm_row["max"] == 240,
   "GET /phone/v1/screens/appraisal exposes events.late_copy_min in piece 3.1 (default 30, range 5-240)")

ok(http(BASE, "/phone/v1/settings/appraisal", APP, {"set": {"events.late_copy_min": 2}})[0] == 400,
   "events.late_copy_min below min refused")
ok(http(BASE, "/phone/v1/settings/appraisal", APP, {"set": {"events.late_copy_min": 300}})[0] == 400,
   "events.late_copy_min above max refused")
ok(http(BASE, "/phone/v1/settings/appraisal", APP, {"set": {"events.late_copy_min": 15.5}})[0] == 400,
   "events.late_copy_min non-integer refused")

# Raise limit to 60 min -> ping reports 60, and a 45-min-old copy is now ON TIME
st_set, _ = http(BASE, "/phone/v1/settings/appraisal", APP, {"set": {"events.late_copy_min": 60}, "note": "wider"})
ok(st_set == 200 and http(BASE, "/phone/v1/ping", APP)[1]["late_copy_min"] == 60,
   "setting events.late_copy_min=60 updates GET /phone/v1/ping")
f_60 = count_flash("read")
st_60, _ = http(BASE, "/phone/v1/turn/words", APP, {
    "message_id": "w-45m-ontime",
    "text": "45 minutes old is on time when limit is 60",
    "sent_at": int((time.time() - 45 * 60) * 1000),
})
ok(st_60 == 200 and wait_for(lambda: count_flash("read") == f_60 + 1),
   "45-min-old copy is on time when late_copy_min=60")

# Lower limit to 5 min -> ping reports 5, and a 10-min-old copy is now LATE
st_set5, _ = http(BASE, "/phone/v1/settings/appraisal", APP, {"set": {"events.late_copy_min": 5}})
ok(st_set5 == 200 and http(BASE, "/phone/v1/ping", APP)[1]["late_copy_min"] == 5,
   "setting events.late_copy_min=5 updates GET /phone/v1/ping")
f_5 = count_flash("read")
st_10m, _ = http(BASE, "/phone/v1/turn/words", APP, {
    "message_id": "w-10m-late",
    "text": "10 minutes old is late when limit is 5",
    "sent_at": int((time.time() - 10 * 60) * 1000),
})
time.sleep(0.25)
ok(st_10m == 200 and count_flash("read") == f_5 and line_wait.is_done("w-10m-late"),
   "10-min-old copy is late when late_copy_min=5 (no Flash, mood line released)")

# Reset back to default 30
ok(http(BASE, "/phone/v1/settings/appraisal", APP, {"reset": "events.late_copy_min"})[0] == 200
   and http(BASE, "/phone/v1/ping", APP)[1]["late_copy_min"] == 30,
   "resetting events.late_copy_min restores 30 in ping")

# =============================================================================
print("4. Trust window (at most 4 days in the past, at most 5 minutes in the future)")
# =============================================================================
now_s = time.time()
ok(rd.trust_ms((now_s - 4 * 86400 + 60) * 1000, now_s) is not None, "3d23h59m ago is trusted")
ok(rd.trust_ms((now_s - 5 * 86400) * 1000, now_s) is None, "5 days ago is NOT trusted")
ok(rd.trust_ms((now_s + 4 * 60) * 1000, now_s) is not None, "4 min in future is trusted")
ok(rd.trust_ms((now_s + 10 * 60) * 1000, now_s) is None, "10 min in future is NOT trusted")
ok(rd.when_sent({"sent_at": (now_s - 5 * 86400) * 1000, "reply_at": (now_s + 10 * 60) * 1000}, now_s) == (now_s, None),
   "when_sent uses trust window for both sent_at and reply_at")
ok(abs(rd.when_sent({"sent_at": (now_s - 2 * 86400) * 1000, "reply_at": (now_s - 2 * 86400 - 60) * 1000}, now_s)[0]
       - (now_s - 2 * 86400)) < 1,
   "when_sent trusts 2-day-old sent_at and reply_at")

# End-to-end via /phone/v1/turn/words:
# 5 days old -> untrusted -> treated as no sent_at -> ON TIME -> runs Flash!
f_tw = count_flash("read")
st_5d, _ = http(BASE, "/phone/v1/turn/words", APP, {
    "message_id": "w-tw-5d",
    "text": "Clock way in the past (5 days old)",
    "sent_at": int((time.time() - 5 * 86400) * 1000),
})
ok(st_5d == 200 and wait_for(lambda: count_flash("read") == f_tw + 1),
   "5 days old sent_at is untrusted -> treated as on time -> runs Flash")

# 10 minutes ahead -> untrusted -> treated as no sent_at -> ON TIME -> runs Flash!
f_tw2 = count_flash("read")
st_10f, _ = http(BASE, "/phone/v1/turn/words", APP, {
    "message_id": "w-tw-10m-future",
    "text": "Clock 10 minutes ahead",
    "sent_at": int((time.time() + 10 * 60) * 1000),
})
ok(st_10f == 200 and wait_for(lambda: count_flash("read") == f_tw2 + 1),
   "10 minutes ahead sent_at is untrusted -> treated as on time -> runs Flash")

# 2 days late -> trusted -> LATE -> no Flash, no mood move!
f_tw3 = count_flash("read")
st_2d, _ = http(BASE, "/phone/v1/turn/words", APP, {
    "message_id": "w-tw-2d-late",
    "text": "Thanks Rivia, two days ago from the outbox!",
    "sent_at": int((time.time() - 2 * 86400) * 1000),
})
time.sleep(0.25)
ok(st_2d == 200 and count_flash("read") == f_tw3 and line_wait.is_done("w-tw-2d-late"),
   "2 days late sent_at is trusted -> LATE (no Flash, mood line released)")

# Reply copy and photo use the same trust window (5 days old -> falls back to now; 10 min future -> falls back to now)
now_check = time.time()
st_r_old, _ = http(BASE, "/phone/v1/turn/reply", APP, {
    "message_id": "rep-tw-5d",
    "text": "Short reply with 5-day-old timestamp.",
    "at": int((now_check - 5 * 86400) * 1000),
    "tool_only": False,
})
rep_row = [r for r in today_rows("reply") if r[3] == "rep-tw-5d"]
ok(st_r_old == 200 and rep_row and abs(rep_row[0][1] - now_check) < 30,
   "reply copy with 5-day-old 'at' uses tablet clock (untrusted)")

JPEG_TW = b"\xff\xd8\xff\xe0" + b"photo-trust-window-5d" * 10
st_p_old, _ = http(BASE, "/phone/v1/turn/image?message_id=img-tw-5d&at=%d" % int((now_check - 5 * 86400) * 1000),
                   APP, raw=JPEG_TW, content_type="image/jpeg")
sha_tw = hashlib.sha256(JPEG_TW).hexdigest()
img_tw_row = [r for r in today_rows("image") if r[3] == "image:" + sha_tw[:64]]
ok(st_p_old == 200 and img_tw_row and abs(img_tw_row[0][1] - now_check) < 30,
   "photo with 5-day-old 'at' uses tablet clock (untrusted)")

JPEG_TW_F = b"\xff\xd8\xff\xe0" + b"photo-trust-window-10m-future" * 10
st_p_fut, _ = http(BASE, "/phone/v1/turn/image?message_id=img-tw-10m&at=%d" % int((now_check + 10 * 60) * 1000),
                   APP, raw=JPEG_TW_F, content_type="image/jpeg")
sha_twf = hashlib.sha256(JPEG_TW_F).hexdigest()
img_twf_row = [r for r in today_rows("image") if r[3] == "image:" + sha_twf[:64]]
ok(st_p_fut == 200 and img_twf_row and abs(img_twf_row[0][1] - now_check) < 30,
   "photo with 10-min-future 'at' uses tablet clock (untrusted)")

# =============================================================================
print("5. Closed day log (rivia_dream.META_UPTO / dream_upto)")
# =============================================================================
dream_cutoff = time.time() - 6 * 3600    # dream closed everything before 6 hours ago
mcon = memory.memory_open()
store.set_meta(mcon, dream.META_UPTO, dream_cutoff)
mcon.close()

# 5a. Late words copy from BEFORE dream_upto (12h ago) -> NO day-log row (but Step 6 still counts, 200 no 'late' field)
st_db, r_db = http(BASE, "/phone/v1/turn/words", APP, {
    "message_id": "w-before-dream",
    "text": "Thanks Rivia, sent before last night's dream",
    "reply_text": "Glad that helped before the dream.",
    "sent_at": int((dream_cutoff - 6 * 3600) * 1000),
    "reply_at": int((dream_cutoff - 6 * 3600 - 60) * 1000),
})
ok(st_db == 200 and "late" not in r_db and r_db["counted"],
   "late words copy before dream_upto: 200, Step 6 counted, unchanged shape")
ok(not [r for r in today_rows() if r[3] in ("w-before-dream", "before:w-before-dream")],
   "late words copy before dream_upto writes NO day-log row")

# 5b. Late words copy from AFTER dream_upto (2h ago) -> DOES write day-log row
st_da, r_da = http(BASE, "/phone/v1/turn/words", APP, {
    "message_id": "w-after-dream",
    "text": "Sent after last night's dream, still late",
    "sent_at": int((dream_cutoff + 4 * 3600) * 1000),
})
ok(st_da == 200 and len([r for r in today_rows("message") if r[3] == "w-after-dream"]) == 1,
   "late words copy after dream_upto DOES write day-log row")

# 5c. Reply copy BEFORE dream_upto -> NO day-log row; AFTER dream_upto -> DOES write day-log row
st_rb1, _ = http(BASE, "/phone/v1/turn/reply", APP, {
    "message_id": "rep-before-dream",
    "text": "Short reply before dream cutoff.",
    "at": int((dream_cutoff - 3600) * 1000),
    "tool_only": False,
})
st_ra1, _ = http(BASE, "/phone/v1/turn/reply", APP, {
    "message_id": "rep-after-dream",
    "text": "Short reply after dream cutoff.",
    "at": int((dream_cutoff + 3600) * 1000),
    "tool_only": False,
})
ok(st_rb1 == 200 and not [r for r in today_rows("reply") if r[3] == "rep-before-dream"],
   "reply copy before dream_upto writes NO day-log row")
ok(st_ra1 == 200 and len([r for r in today_rows("reply") if r[3] == "rep-after-dream"]) == 1,
   "reply copy after dream_upto DOES write day-log row")

# 5d. Photo BEFORE dream_upto -> NO day-log row (photo file still saved); AFTER dream_upto -> DOES write day-log row
JPEG_BEFORE = b"\xff\xd8\xff\xe0" + b"photo-before-dream-cutoff" * 10
sha_before = hashlib.sha256(JPEG_BEFORE).hexdigest()
st_pb, rpb = http(BASE, "/phone/v1/turn/image?message_id=img-before-dream&at=%d" % int((dream_cutoff - 3600) * 1000),
                  APP, raw=JPEG_BEFORE, content_type="image/jpeg")
ok(st_pb == 200 and rpb["kept"] is True and not [r for r in today_rows("image") if r[3] == "image:" + sha_before[:64]],
   "photo before dream_upto writes NO day-log row (photo file still kept)")

JPEG_AFTER = b"\xff\xd8\xff\xe0" + b"photo-after-dream-cutoff" * 10
sha_after = hashlib.sha256(JPEG_AFTER).hexdigest()
st_pa, rpa = http(BASE, "/phone/v1/turn/image?message_id=img-after-dream&at=%d" % int((dream_cutoff + 3600) * 1000),
                  APP, raw=JPEG_AFTER, content_type="image/jpeg")
ok(st_pa == 200 and rpa["kept"] is True and len([r for r in today_rows("image") if r[3] == "image:" + sha_after[:64]]) == 1,
   "photo after dream_upto DOES write day-log row")

full_srv.should_exit = True
print("\n%d checks passed" % COUNT["n"])
