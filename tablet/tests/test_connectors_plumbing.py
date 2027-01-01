"""Connectors, part 2 (tablet): end-to-end plumbing tests.

Covers:
  1. Day-log tool rows by per-connector remember setting ('none' | 'note' | 'details') and l9 switch;
     'log' field stripped before reaching Gemini.
  2. Acting-tool Confirm step (mode 1): needs_confirm (ok=True), core.db connector_pending,
     GET screens/connectors/pending, POST settings/connectors/confirm (confirm, decline, 409 double-decide,
     404 unknown, 413 >2048 bytes, 10-min expiry via fake clock), turn/context 'actions'
     (each decision reported once, preview=1 does not consume), mood safety & admin-token refusal.
  3. Stored skill mode 2 for tool:hello_mark (door='app_button' runs directly; door='code' clamped to 1).
  4. kit.google_request & hello_cloud: missing scope -> needs_google_permission (ok=True to Gemini),
     granted scope via fake HTTP (connect=5s, read=15s), bad URLs & undeclared scopes refused,
     401 refreshes once, zero token leakage in any kit return value or stderr log.
  5. GET /phone/v1/screens/connectors and POST /phone/v1/settings/connectors schema, missing scopes, modes, no secrets.
  6. core/rivia_connector_settings.py: unknown connectors kept, atomic write, app_button only, edit log,
     and Drive code archive includes state/apps_settings.json(l).
  7. summary_fn validation (missing key, missing callable, signature mismatch, async summary_fn).
  8. Dream prompt rendering ('Rivia used Hello: ...'), tool_grades, and context_view 'Earlier today'.
  9. connector_pending retention (7 days / 200 rows cap).
 10. Taint rule (untrusted_output validation, Hub/screens view, 10-min Confirm override on mode-2 acting tools).

Throwaway RIVIA_DIR, DOT dir and fake HTTP; never touches ~/rivia, ~/.rivia, live code or Google.
    python test_connectors_plumbing.py
"""
import asyncio
import contextlib
import io
import json
import os
import secrets
import socket
import sqlite3
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs

import _paths  # tests/_paths.py: the one place tests learn where the code is
_paths.add_code_to_path()

TMP = tempfile.mkdtemp()
DOT = os.path.join(TMP, "dot")
os.makedirs(DOT, mode=0o700)
RIVIA_DIR = os.path.join(TMP, "rivia")
os.makedirs(os.path.join(RIVIA_DIR, "logs"), exist_ok=True)
os.makedirs(os.path.join(RIVIA_DIR, "state"), exist_ok=True)
FIXTURE_CONNECTORS = str(_paths.FIXTURES / "connectors")
TOKEN_FILE = os.path.join(DOT, "google_token.json")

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
    RIVIA_GOOGLE_TOKEN_PATH=TOKEN_FILE,
    RIVIA_GOOGLE_CLIENT_ID="test-client-id",
    RIVIA_GOOGLE_CLIENT_SECRET="test-client-secret",
    RIVIA_CONNECTORS_DIR=FIXTURE_CONNECTORS,
    RIVIA_NRC_LEXICON=os.path.join(TMP, "none.txt"),
)
for _k in ("RIVIA_CONNECTORS", "RIVIA_APPS", "RIVIA_APPS_DIR", "RIVIA_MEMORY_LOG", "RIVIA_TRUST_KILL"):
    os.environ.pop(_k, None)

import uvicorn  # noqa: E402
from fastmcp import Client  # noqa: E402

import rivia_appkit as appkit  # noqa: E402
import rivia_connectors as connectors  # noqa: E402
import rivia_connector_settings as connector_settings  # noqa: E402
import rivia_auth as ra  # noqa: E402
import rivia_dream as dream  # noqa: E402
import rivia_emotion as emo  # noqa: E402
import rivia_gcal as gcal  # noqa: E402
import rivia_google as google  # noqa: E402
import rivia_memory as memory  # noqa: E402
import rivia_memory_app as mapp  # noqa: E402
import rivia_normal as normal  # noqa: E402
import rivia_registry as reg  # noqa: E402
import rivia_server as rs  # noqa: E402
import rivia_skills as skills  # noqa: E402
import rivia_taint as taint  # noqa: E402
import rivia_toggles as toggles  # noqa: E402
import rivia_trust as _trust  # noqa: E402
# T155 round 2: an acting connector tool not on trust.REVIEWED_ACTING_TOOLS is always asked first. This suite's fixture
# acting tool plays a reviewed tool so it can still test mode 2 (the hard-limit suite tests the unreviewed case).
_trust.REVIEWED_ACTING_TOOLS = dict(_trust.REVIEWED_ACTING_TOOLS, hello=frozenset({"hello_mark"}))
_orig_installed = connectors.is_installed_connector
connectors.is_installed_connector = lambda n: n == "hello" or _orig_installed(n)   # the fixture plays the installed reviewed connector
import rivia_tools as tools  # noqa: E402

HELLO_SCOPE = "https://www.googleapis.com/auth/hello.fake"
FAKE_ACCESS = "ya29.fake-access-secret-987654321"
FAKE_REFRESH = "1//fake-refresh-secret-123456789"
FAKE_ACCESS_2 = "ya29.fake-refreshed-secret-555555555"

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


# =============================================================================
# Fake Google token endpoint (loopback) for 401 refresh testing
# =============================================================================
TOKEN_HITS = []


class FakeTokenHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        form = {k: v[-1] for k, v in parse_qs(self.rfile.read(n).decode()).items()}
        TOKEN_HITS.append(form)
        if form.get("grant_type") == "refresh_token" and form.get("refresh_token") == FAKE_REFRESH:
            body = json.dumps({
                "access_token": FAKE_ACCESS_2,
                "expires_in": 3600,
                "token_type": "Bearer",
                "scope": google.SCOPE_ALL + " " + HELLO_SCOPE,
            }).encode()
            status = 200
        else:
            body = json.dumps({"error": "invalid_grant", "error_description": "expired"}).encode()
            status = 400
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


tok_srv = HTTPServer(("127.0.0.1", 0), FakeTokenHandler)
threading.Thread(target=tok_srv.serve_forever, daemon=True).start()
os.environ["RIVIA_GOOGLE_TOKEN_URL"] = "http://127.0.0.1:%d/token" % tok_srv.server_address[1]


# =============================================================================
# Fake clock for connectors
# =============================================================================
FAKE_NOW = [1_765_400_000.0]
connectors.NOW = lambda: FAKE_NOW[0]


def http(base, path, token=None, body=None, method=None, raw=None):
    data = raw if raw is not None else (json.dumps(body).encode("utf-8") if body is not None else None)
    verb = method or ("POST" if data is not None else "GET")
    req = urllib.request.Request(base + path, data=data, method=verb)
    if token:
        req.add_header("Authorization", "Bearer " + token)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        txt = e.read().decode()
        try:
            return e.code, json.loads(txt)
        except ValueError:
            return e.code, txt


def tool_rows_today():
    con = memory.today_open()
    try:
        return [
            {"id": r[0], "at": r[1], "kind": r[2], "text": r[3], "meta": json.loads(r[4] or "{}")}
            for r in con.execute("select id, at, kind, text, meta from events where kind = 'tool' order by id")
        ]
    finally:
        con.close()


def clear_today():
    con = memory.today_open()
    try:
        con.execute("delete from events")
    finally:
        con.close()


def hello_marks():
    p = os.path.join(RIVIA_DIR, "connectors", "hello", "hello.db")
    if not os.path.exists(p):
        return []
    con = sqlite3.connect(p)
    try:
        has = con.execute("select 1 from sqlite_master where type='table' and name='marks'").fetchone()
        if not has:
            return []
        return [r[0] for r in con.execute("select note from marks order by id").fetchall()]
    finally:
        con.close()


# =============================================================================
# Start real test server
# =============================================================================
with socket.socket() as s:
    s.bind(("127.0.0.1", 0))
    PORT = s.getsockname()[1]

tools.reset_install()
server = uvicorn.Server(uvicorn.Config(rs.public_app(), host="127.0.0.1", port=PORT, log_level="warning"))
threading.Thread(target=server.run, daemon=True).start()
for _ in range(200):
    if server.started:
        break
    time.sleep(0.05)
ok(server.started, "real test server started with fixture apps")

BASE = "http://127.0.0.1:%d" % PORT
APP_TOK = ra.mint_door_token("app", 1)["token"]
ADMIN_TOK = ra.mint_door_token("admin", 1)["token"]
RIVIA_URL = BASE + "/rivia/v1/mcp"

# Seed initial neutral mood so we can verify mood never changes across all of Part 2
emo.write(0, 0, 0, cause="apps2 init", door="code")
mood_before = emo.read()


async def call_rivia(tool_name, args=None):
    async with Client(RIVIA_URL, auth=APP_TOK) as c:
        res = await c.call_tool(tool_name, args or {}, raise_on_error=False)
        return res.structured_content or {}


try:
    # =========================================================================
    print("1. connector_settings: unknown connectors kept, atomic, app_button only, backup state archive")
    # =========================================================================
    # Pre-seed an unknown connector entry in settings file
    with open(connector_settings.path(), "w", encoding="utf-8") as fh:
        json.dump({"version": 1, "connectors": {"future_conn": {"remember": "details"}}}, fh)

    ok(connector_settings.get_remember("hello", default="none") == "none",
       "default remember falls back to manifest default")
    ok(connector_settings.get_remember("future_conn", default="none") == "details",
       "saved entry for unknown connector is read cleanly")

    # Non-app_button door refused
    door_refused = False
    try:
        connector_settings.set_remember("hello", "note", door="rivia")
    except connector_settings.ConnectorSettingsError as e:
        door_refused = (e.status == 403 and e.code == "not_allowed")
    ok(door_refused, "connector_settings refuses non-app_button door with 403 not_allowed")

    # app_button write succeeds atomically and preserves unknown connector
    res_set = connector_settings.set_remember("hello", "note", door="app_button", default="none", note="prefer note",
                                              now=FAKE_NOW[0])
    ok(res_set["remember"] == "note" and len(res_set["changes"]) == 1,
       "set_remember updates hello to 'note' via app_button")
    ok(not os.path.exists(connector_settings.path() + ".tmp"), "atomic write leaves no .tmp file")
    raw_saved = json.load(open(connector_settings.path(), encoding="utf-8"))
    ok(raw_saved["connectors"].get("future_conn") == {"remember": "details"}
       and raw_saved["connectors"].get("hello") == {"remember": "note"}
       and "apps" not in raw_saved,
       "unknown connector entry preserved alongside hello under 'connectors' key")
    log_lines = [json.loads(line) for line in open(connector_settings.log_path(), encoding="utf-8") if line.strip()]
    ok(len(log_lines) == 1 and log_lines[0]["who"] == "app_button" and log_lines[0]["connector"] == "hello",
       "edit log recorded with connector='hello'")

    # Verify unlocked defaults to empty and enforces door='app_button'
    ok(connector_settings.get_unlocked("hello") == [] and connector_settings.is_unlocked("hello", "hello_mark") is False,
       "unlocked list defaults to empty (acting tools locked by default)")
    ul_door_refused = False
    try:
        connector_settings.set_unlocked("hello", "hello_mark", True, door="rivia")
    except connector_settings.ConnectorSettingsError as e:
        ul_door_refused = (e.status == 403 and e.code == "not_allowed")
    ok(ul_door_refused, "set_unlocked refuses non-app_button door with 403 not_allowed")

    # Verify top-level ~/rivia/*.json(l) backup state archive includes apps_settings files
    arc_names = {name for name, _data in gcal.archive_entries("code")}
    ok("state/apps_settings.json" in arc_names and "state/apps_settings_edits.jsonl" in arc_names,
       "Drive code archive automatically includes state/apps_settings.json and state/apps_settings_edits.jsonl")

    # Round 2 item 8: concurrent connector_settings writes guarded by Lock + unique temp files
    conc_errs = []
    bar_set = threading.Barrier(4)

    def _writer_worker(idx):
        try:
            bar_set.wait(timeout=5)
            vals = ("none", "note", "details")
            for step in range(8):
                connector_settings.set_remember("hello", vals[(idx + step) % 3], door="app_button",
                                                default="none", now=FAKE_NOW[0] + step)
        except Exception as exc:  # noqa: BLE001
            conc_errs.append(exc)

    w_threads = [threading.Thread(target=_writer_worker, args=(i,)) for i in range(4)]
    for t in w_threads:
        t.start()
    for t in w_threads:
        t.join(timeout=15)
    leftover_tmps = [f for f in os.listdir(RIVIA_DIR) if ".connector_settings." in f and f.endswith(".tmp")]
    conc_saved = json.load(open(connector_settings.path(), encoding="utf-8"))
    ok(not conc_errs and not leftover_tmps and conc_saved["connectors"].get("future_conn") == {"remember": "details"}
       and conc_saved["connectors"].get("hello", {}).get("remember") in ("none", "note", "details"),
       "concurrent connector_settings writes are lock-guarded with unique temp files and leave valid JSON")

    # =========================================================================
    print("2. Remember modes ('note', 'details', 'none') and l9 switch on hello_peek")
    # =========================================================================
    toggles.set_switch("connector.hello", True, door="app_button", note="enable hello")
    toggles.set_switch("l9", True, door="app_button", note="enable day log")
    clear_today()

    # remember = "note"
    st_s1, r_s1 = http(BASE, "/phone/v1/settings/connectors", APP_TOK, {"connector": "hello", "remember": "note"})
    ok(st_s1 == 200 and r_s1["ok"] is True and r_s1["remember"] == "note",
       "POST /phone/v1/settings/connectors sets hello remember='note'")
    peek_note = asyncio.run(call_rivia("hello_peek", {"topic": "alpha"}))
    ok(peek_note.get("ok") is True and peek_note.get("topic") == "alpha" and "log" not in peek_note,
       "hello_peek reply reaches Gemini without 'log' field: %s" % peek_note)
    tr1 = tool_rows_today()
    ok(len(tr1) == 1 and tr1[0]["text"] == "Checked hello alpha."
       and tr1[0]["meta"]["connector"] == "hello" and tr1[0]["meta"]["tool"] == "hello_peek"
       and tr1[0]["meta"]["remember"] == "note",
       "remember='note' writes only the note sentence: %s" % tr1)

    # remember = "details"
    st_s2, r_s2 = http(BASE, "/phone/v1/settings/connectors", APP_TOK, {"connector": "hello", "remember": "details"})
    ok(st_s2 == 200 and r_s2["remember"] == "details", "POST /phone/v1/settings/connectors sets hello remember='details'")
    peek_det = asyncio.run(call_rivia("hello_peek", {"topic": "beta"}))
    ok(peek_det.get("ok") is True and "log" not in peek_det, "hello_peek strips 'log' in details mode")
    tr2 = tool_rows_today()
    ok(len(tr2) == 2 and tr2[-1]["text"] == "Checked hello beta. Found 0 mark(s)."
       and tr2[-1]["meta"]["remember"] == "details",
       "remember='details' writes note + ' ' + details: %s" % tr2[-1])

    # remember = "none"
    st_s3, r_s3 = http(BASE, "/phone/v1/settings/connectors", APP_TOK, {"connector": "hello", "remember": "none"})
    ok(st_s3 == 200 and r_s3["remember"] == "none", "POST /phone/v1/settings/connectors sets hello remember='none'")
    asyncio.run(call_rivia("hello_peek", {"topic": "gamma"}))
    ok(len(tool_rows_today()) == 2, "remember='none' writes no day-log row")

    # l9 OFF: nothing written even when remember = "details"
    http(BASE, "/phone/v1/settings/connectors", APP_TOK, {"connector": "hello", "remember": "details"})
    toggles.set_switch("l9", False, door="app_button", note="turn off l9")
    asyncio.run(call_rivia("hello_peek", {"topic": "delta"}))
    ok(len(tool_rows_today()) == 2, "with l9 OFF, nothing is written to today.db")
    toggles.set_switch("l9", True, door="app_button", note="turn l9 back on")

    # =========================================================================
    print("2b. Acting-tool lock by default, unlock/lock via settings route, tools_version, screens/connectors")
    # =========================================================================
    async def list_tool_names():
        async with Client(RIVIA_URL, auth=APP_TOK) as c:
            return {t.name for t in await c.list_tools()}

    listed_fresh = asyncio.run(list_tool_names())
    mt_fresh = asyncio.run(call_rivia("my_tools", {}))
    mt_fresh_names = {t["name"] for t in mt_fresh.get("tools") or []}
    ok(listed_fresh == {"check_myself", "my_tools", "my_recent_tool_use", "my_skills", "read_skill",
                        "check_my_plan", "search_rules", "suggest_rule", "suggest_goal", "request_blueprint", "my_blueprints", "request_agent_job", "my_agent_jobs",
                        "my_routine_notes", "my_mail_rules", "set_mail_rule", "my_talk_queue", "checkin_evidence", "my_triggers", "suggest_trigger", "add_trigger", "my_followups", "track_promise", "close_followup", "my_activity", "hand_off", "my_handoffs", "my_notebooks", "search_notebook", "add_note", "my_plugins", "plugin_parts", "my_plugin_drafts", "change_plugin_draft", "my_projects", "hello_greet", "hello_peek", "hello_cloud"}
       and "hello_mark" not in listed_fresh and "hello_mark" not in mt_fresh_names,
       "fresh install lists only reads tools in tools/list and my_tools (hello_mark hidden): %s" % sorted(listed_fresh))

    # Direct call to locked acting tool returns code 'locked' and writes nothing
    pnd_pre_lock = len(connectors.list_pending())
    locked_call = asyncio.run(call_rivia("hello_mark", {"note": "blocked-while-locked"}))
    ok(locked_call == {"ok": False, "code": "locked"}
       and hello_marks() == [] and len(connectors.list_pending()) == pnd_pre_lock,
       "direct call to locked acting tool gives code 'locked' with no side effect: %s" % locked_call)

    # GET /phone/v1/screens/connectors shows locked=True and mode=0 for locked acting tool
    st_sl, scr_lock = http(BASE, "/phone/v1/screens/connectors", APP_TOK)
    sl_hello = [a for a in scr_lock["connectors"] if a["name"] == "hello"][0]
    sl_tools = {t["name"]: t for t in sl_hello["tools"]}
    ok(st_sl == 200
       and sl_tools["hello_mark"]["locked"] is True and sl_tools["hello_mark"]["mode"] == 0
       and sl_tools["hello_greet"]["locked"] is False and sl_tools["hello_greet"]["mode"] == 1,
       "screens/connectors reports locked acting tool with locked=True, mode=0 and reads tool locked=False: %s" % sl_tools)

    # Route refuses unlocking a reads tool, another connector's tool, bad unlocked value, and admin/missing token
    st_rd, r_rd = http(BASE, "/phone/v1/settings/connectors", APP_TOK,
                       {"connector": "hello", "tool": "hello_greet", "unlocked": True})
    ok(st_rd == 400 and r_rd["ok"] is False and r_rd["code"] == "not_acting_tool",
       "route refuses unlocking a reads tool: %s %s" % (st_rd, r_rd))
    st_ot, r_ot = http(BASE, "/phone/v1/settings/connectors", APP_TOK,
                       {"connector": "hello", "tool": "with_tests_echo", "unlocked": True})
    ok(st_ot == 404 and r_ot["ok"] is False and r_ot["code"] == "unknown_tool",
       "route refuses unlocking another connector's tool: %s %s" % (st_ot, r_ot))
    st_bv, r_bv = http(BASE, "/phone/v1/settings/connectors", APP_TOK,
                       {"connector": "hello", "tool": "hello_mark", "unlocked": "yes"})
    ok(st_bv == 400 and r_bv["ok"] is False and r_bv["code"] == "bad_value",
       "route refuses non-bool unlocked value: %s %s" % (st_bv, r_bv))
    ok(http(BASE, "/phone/v1/settings/connectors", ADMIN_TOK,
            {"connector": "hello", "tool": "hello_mark", "unlocked": True})[0] == 403,
       "unlock route refuses admin token with 403")
    ok(http(BASE, "/phone/v1/settings/connectors", None,
            {"connector": "hello", "tool": "hello_mark", "unlocked": True})[0] == 401,
       "unlock route refuses missing token with 401")

    # Unlock hello_mark through POST /phone/v1/settings/connectors: tools_version changes, tool listed, edit log updated
    ver_before_ul = http(BASE, "/phone/v1/ping", APP_TOK)[1]["tools_version"]
    log_n_before_ul = len([l for l in open(connector_settings.log_path(), encoding="utf-8") if l.strip()])
    st_ul, r_ul = http(BASE, "/phone/v1/settings/connectors", APP_TOK,
                       {"connector": "hello", "tool": "hello_mark", "unlocked": True, "note": "earned level-up"})
    ver_after_ul = http(BASE, "/phone/v1/ping", APP_TOK)[1]["tools_version"]
    log_lines_ul = [json.loads(l) for l in open(connector_settings.log_path(), encoding="utf-8") if l.strip()]
    ok(st_ul == 200 and r_ul["ok"] is True and r_ul["tool"] == "hello_mark" and r_ul["unlocked"] is True
       and ver_after_ul != ver_before_ul
       and len(log_lines_ul) == log_n_before_ul + 1
       and log_lines_ul[-1]["who"] == "app_button" and log_lines_ul[-1]["tool"] == "hello_mark",
       "unlocking via route updates connector_settings, edit log, and ping tools_version: %s" % r_ul)
    ok("hello_mark" in asyncio.run(list_tool_names())
       and connector_settings.get_remember("hello", default="none") == "details",
       "unlocking lists hello_mark and preserves hello's remember setting")
    st_su, scr_ul = http(BASE, "/phone/v1/screens/connectors", APP_TOK)
    su_mark = [t for t in [a for a in scr_ul["connectors"] if a["name"] == "hello"][0]["tools"] if t["name"] == "hello_mark"][0]
    ok(st_su == 200 and su_mark["locked"] is False and su_mark["mode"] == 1,
       "screens/connectors shows unlocked hello_mark with locked=False and mode=1: %s" % su_mark)

    # Verify wrapper kept exact FastMCP inputSchema for connector tools
    async def list_schemas():
        async with Client(RIVIA_URL, auth=APP_TOK) as c:
            return {t.name: (t.inputSchema or {}) for t in await c.list_tools()}

    schemas = asyncio.run(list_schemas())
    ok("note" in (schemas.get("hello_mark", {}).get("properties") or {})
       and "topic" in (schemas.get("hello_peek", {}).get("properties") or {})
       and "item" in (schemas.get("hello_cloud", {}).get("properties") or {}),
       "wrapper preserves exact FastMCP inputSchema parameters for wrapped connector tools")

    # =========================================================================
    print("3. hello_mark at mode 1: Confirm, Decline, Expiry, 409/404/413, turn/context actions, mood safety")
    # =========================================================================
    clear_today()
    # Drain any prior actions on turn/context
    http(BASE, "/phone/v1/turn/context", APP_TOK)

    # 3a. Confirm path
    m1 = asyncio.run(call_rivia("hello_mark", {"note": "dentist-tue"}))
    ok(m1.get("ok") is True and m1.get("status") == "needs_confirm"
       and isinstance(m1.get("confirm_id"), str) and len(m1["confirm_id"]) == 16
       and m1.get("summary") == "Add hello mark 'dentist-tue'"
       and "Confirm" in (m1.get("say") or ""),
       "hello_mark mode 1 returns ok=True needs_confirm: %s" % m1)
    ok(hello_marks() == [], "hello_mark mode 1 did NOT write hello.db before Confirm")

    # Check calls log recorded needs_confirm as ok=True with code='needs_confirm' (Round 2 item 4)
    c_before = tools.list_call_rows(limit=10, door="app", tool="hello_mark")
    ok(len(c_before) >= 1 and c_before[0]["ok"] is True and c_before[0]["code"] == "needs_confirm",
       "needs_confirm call logged as ok=True with code='needs_confirm': %s" % (c_before[:1],))

    st_pnd, r_pnd = http(BASE, "/phone/v1/screens/connectors/pending", APP_TOK)
    ok(st_pnd == 200 and r_pnd["ok"] is True and len(r_pnd["pending"]) == 1
       and r_pnd["pending"][0]["id"] == m1["confirm_id"]
       and r_pnd["pending"][0]["connector"] == "hello"
       and r_pnd["pending"][0]["label"] == "Hello"
       and r_pnd["pending"][0]["tool"] == "hello_mark"
       and r_pnd["pending"][0]["summary"] == "Add hello mark 'dentist-tue'"
       and "args_json" not in r_pnd["pending"][0] and "args" not in r_pnd["pending"][0],
       "GET /phone/v1/screens/connectors/pending lists open action without args: %s" % r_pnd)

    # Admin token and no token refused on confirm & pending routes
    ok(http(BASE, "/phone/v1/settings/connectors/confirm", ADMIN_TOK, {"id": m1["confirm_id"], "decision": "confirm"})[0] == 403,
       "confirm route refuses admin token with 403")
    ok(http(BASE, "/phone/v1/settings/connectors/confirm", None, {"id": m1["confirm_id"], "decision": "confirm"})[0] == 401,
       "confirm route refuses missing token with 401")

    # Body cap 2048 on confirm
    st_big, r_big = http(BASE, "/phone/v1/settings/connectors/confirm", APP_TOK, raw=b"{" + b" " * 2050 + b"}")
    ok(st_big == 413 and r_big["code"] == "too_big", "confirm enforces 2048-byte body cap: %s %s" % (st_big, r_big))

    # Confirm via phone tap
    n_calls_before = len(tools.list_call_rows(limit=100, door="app", tool="hello_mark"))
    st_cf, r_cf = http(BASE, "/phone/v1/settings/connectors/confirm", APP_TOK,
                       {"id": m1["confirm_id"], "decision": "confirm"})
    ok(st_cf == 200 and r_cf["ok"] is True and r_cf["state"] == "confirmed"
       and "dentist-tue" in r_cf["result_summary"],
       "POST /phone/v1/settings/connectors/confirm executes action: %s" % r_cf)
    ok(hello_marks() == ["dentist-tue"], "confirmed hello_mark wrote its row to hello.db")
    n_calls_after = len(tools.list_call_rows(limit=100, door="app", tool="hello_mark"))
    ok(n_calls_after == n_calls_before + 1, "confirmed action execution logged in core.db calls (door app)")
    c_after_cf = tools.list_call_rows(limit=5, door="app", tool="hello_mark")
    ok(c_after_cf and c_after_cf[0]["ok"] is True and c_after_cf[0]["code"] is None,
       "real confirmed execution logs ok=True with code=None: %s" % (c_after_cf[:1],))
    tr_cf = tool_rows_today()
    ok(len(tr_cf) == 1 and "Added hello mark 'dentist-tue'." in tr_cf[0]["text"]
       and "Total marks: 1." in tr_cf[0]["text"],
       "confirmed action wrote day-log row under remember='details': %s" % tr_cf)

    # Second decision answers 409
    st_cf2, r_cf2 = http(BASE, "/phone/v1/settings/connectors/confirm", APP_TOK,
                         {"id": m1["confirm_id"], "decision": "confirm"})
    ok(st_cf2 == 409 and r_cf2["ok"] is False and r_cf2["code"] == "already_decided",
       "second decision on confirmed action answers 409 already_decided: %s" % r_cf2)

    # Unknown id answers 404
    st_nf, r_nf = http(BASE, "/phone/v1/settings/connectors/confirm", APP_TOK,
                       {"id": "deadbeefdeadbeef", "decision": "confirm"})
    ok(st_nf == 404 and r_nf["ok"] is False and r_nf["code"] == "not_found",
       "unknown confirm id answers 404 not_found")

    # 3b. Decline path
    m2 = asyncio.run(call_rivia("hello_mark", {"note": "skip-this"}))
    st_dec, r_dec = http(BASE, "/phone/v1/settings/connectors/confirm", APP_TOK,
                         {"id": m2["confirm_id"], "decision": "decline"})
    ok(st_dec == 200 and r_dec["ok"] is True and r_dec["state"] == "declined",
       "decline marks pending action declined: %s" % r_dec)
    ok(hello_marks() == ["dentist-tue"], "declined action did NOT write hello.db")
    tr_dec = tool_rows_today()
    ok(len(tr_dec) == 2 and tr_dec[-1]["text"] == "Add hello mark 'skip-this' (he declined)",
       "declined action wrote '<summary> (he declined)' to day log: %s" % tr_dec[-1])
    ok(http(BASE, "/phone/v1/settings/connectors/confirm", APP_TOK,
            {"id": m2["confirm_id"], "decision": "confirm"})[0] == 409,
       "confirming an already-declined action answers 409")

    # 3c. Expiry after 10 minutes (fake clock)
    m3 = asyncio.run(call_rivia("hello_mark", {"note": "too-late"}))
    FAKE_NOW[0] += 601.0
    st_pnd_exp, r_pnd_exp = http(BASE, "/phone/v1/screens/connectors/pending", APP_TOK)
    ok(st_pnd_exp == 200 and r_pnd_exp["pending"] == [],
       "after 10 minutes, expired action no longer shows as open pending")
    st_exp_cf, r_exp_cf = http(BASE, "/phone/v1/settings/connectors/confirm", APP_TOK,
                               {"id": m3["confirm_id"], "decision": "confirm"})
    ok(st_exp_cf == 409 and r_exp_cf["ok"] is False and r_exp_cf["code"] == "expired",
       "confirming an expired action answers 409 expired: %s" % r_exp_cf)
    tr_exp = tool_rows_today()
    ok(len(tr_exp) == 3 and tr_exp[-1]["text"] == "Add hello mark 'too-late' (it expired)",
       "expired action wrote '<summary> (it expired)' once to day log: %s" % tr_exp[-1])

    # Also test direct confirm on an overdue pending row before screens/connectors/pending was read
    m4 = asyncio.run(call_rivia("hello_mark", {"note": "direct-expire"}))
    FAKE_NOW[0] += 601.0
    st_exp_d, r_exp_d = http(BASE, "/phone/v1/settings/connectors/confirm", APP_TOK,
                             {"id": m4["confirm_id"], "decision": "confirm"})
    ok(st_exp_d == 409 and r_exp_d["code"] == "expired",
       "confirm directly on overdue pending row marks expired and answers 409 expired")

    # 3d. Round 2 item 1: confirmed, declined, expired and failed rows wipe args_json to '{}' and keep compact result_json
    m_fail = asyncio.run(call_rivia("hello_mark", {"note": "secret-fail-arg"}))
    toggles.set_switch("connector.hello", False, door="app_button", note="disable to trigger failed confirm")
    st_fsw, r_fsw = http(BASE, "/phone/v1/settings/connectors/confirm", APP_TOK,
                         {"id": m_fail["confirm_id"], "decision": "confirm"})
    toggles.set_switch("connector.hello", True, door="app_button", note="re-enable hello")
    ok(st_fsw == 409 and r_fsw["code"] == "switched_off", "confirming while connector off fails with 409 switched_off")

    pcon_chk = connectors._pending_open()
    try:
        decided_rows = {
            r[0]: {"state": r[1], "args_json": r[2], "result_json": r[3], "summary": r[4]}
            for r in pcon_chk.execute(
                "select id, state, args_json, result_json, summary from connector_pending where id in (?,?,?,?,?)",
                (m1["confirm_id"], m2["confirm_id"], m3["confirm_id"], m4["confirm_id"], m_fail["confirm_id"]),
            ).fetchall()
        }
    finally:
        pcon_chk.close()
    ok(len(decided_rows) == 5, "all 5 decided/expired rows exist in connector_pending")
    for pid_k, exp_state, exp_ok, exp_code in (
        (m1["confirm_id"], "confirmed", True, None),
        (m2["confirm_id"], "declined", False, "declined"),
        (m3["confirm_id"], "expired", False, "expired"),
        (m4["confirm_id"], "expired", False, "expired"),
        (m_fail["confirm_id"], "failed", False, "switched_off"),
    ):
        row_d = decided_rows[pid_k]
        res_d = json.loads(row_d["result_json"]) if row_d["result_json"] else None
        ok(row_d["state"] == exp_state and row_d["args_json"] == "{}"
           and res_d == {"ok": exp_ok, "code": exp_code}
           and bool(row_d["summary"]),
           "connector_pending %s row wipes args_json and keeps compact result_json only: %s" % (exp_state, row_d))

    # 3e. turn/context "actions" reports each decision exactly once; preview=1 does NOT consume
    st_pv, r_pv = http(BASE, "/phone/v1/turn/context?preview=1", APP_TOK)
    expected_actions = [
        {"summary": "Add hello mark 'dentist-tue'", "state": "confirmed"},
        {"summary": "(he tapped Cancel: nothing was changed and this card is gone) Add hello mark 'skip-this'", "state": "declined"},
        {"summary": "(nobody tapped in time: nothing was changed and this card is gone) Add hello mark 'too-late'", "state": "expired"},
        {"summary": "(nobody tapped in time: nothing was changed and this card is gone) Add hello mark 'direct-expire'", "state": "expired"},
        {"summary": "Add hello mark 'secret-fail-arg'", "state": "failed"},
    ]
    ok(st_pv == 200 and r_pv.get("actions") == expected_actions,
       "turn/context preview=1 returns all decided actions without consuming: %s" % r_pv.get("actions"))
    st_tc1, r_tc1 = http(BASE, "/phone/v1/turn/context", APP_TOK)
    ok(st_tc1 == 200 and r_tc1.get("actions") == expected_actions,
       "turn/context (record=True) returns all decided actions once")
    st_tc2, r_tc2 = http(BASE, "/phone/v1/turn/context", APP_TOK)
    ok(st_tc2 == 200 and r_tc2.get("actions") == [],
       "next turn/context returns empty actions (each decision reported once)")

    # 3f. Round 2 item 2: stuck 'running' rows (>120 s) marked failed (interrupted), args wiped, reported once
    stuck_t = FAKE_NOW[0]
    p_stuck_1 = connectors.create_pending("hello", "hello_mark", {"note": "secret-stuck-1"}, "Stuck run 1", now=stuck_t)
    p_stuck_2 = connectors.create_pending("hello", "hello_mark", {"note": "secret-stuck-2"}, "Stuck run 2", now=stuck_t)
    p_fresh_run = connectors.create_pending("hello", "hello_mark", {"note": "still-running"}, "Fresh run", now=stuck_t)
    pcon_st = connectors._pending_open()
    try:
        pcon_st.execute("update connector_pending set state = 'running', started_at = ? where id in (?,?)",
                        (stuck_t, p_stuck_1, p_stuck_2))
        pcon_st.execute("update connector_pending set state = 'running', started_at = ? where id = ?",
                        (stuck_t + 100.0, p_fresh_run))
    finally:
        pcon_st.close()

    # Advance 125 s: p_stuck_1 & p_stuck_2 are >120 s old, p_fresh_run is only 25 s old
    FAKE_NOW[0] = stuck_t + 125.0
    connectors.list_pending()
    pcon_st = connectors._pending_open()
    try:
        st_rows = {
            r[0]: (r[1], r[2], r[3])
            for r in pcon_st.execute(
                "select id, state, args_json, result_json from connector_pending where id in (?,?,?)",
                (p_stuck_1, p_stuck_2, p_fresh_run),
            ).fetchall()
        }
    finally:
        pcon_st.close()
    ok(st_rows[p_stuck_1] == ("failed", "{}", '{"code": "interrupted", "ok": false}')
       and st_rows[p_stuck_2] == ("failed", "{}", '{"code": "interrupted", "ok": false}')
       and st_rows[p_fresh_run][0] == "running",
       "stuck 'running' rows (>120 s) become failed/interrupted with args wiped while fresh running row stays running")
    st_st_tc, r_st_tc = http(BASE, "/phone/v1/turn/context", APP_TOK)
    ok(st_st_tc == 200 and r_st_tc.get("actions") == [
        {"summary": "Stuck run 1", "state": "failed"},
        {"summary": "Stuck run 2", "state": "failed"},
    ], "stuck running rows reported once in turn/context actions: %s" % r_st_tc.get("actions"))
    ok(http(BASE, "/phone/v1/turn/context", APP_TOK)[1].get("actions") == [],
       "stuck running rows not reported a second time")

    # Also verify recovery at load_all() for the remaining running row once >120 s passes
    FAKE_NOW[0] = stuck_t + 250.0
    connectors.load_all()
    pcon_st = connectors._pending_open()
    try:
        r_ld = pcon_st.execute(
            "select state, args_json, result_json from connector_pending where id = ?", (p_fresh_run,)
        ).fetchone()
    finally:
        pcon_st.close()
    ok(r_ld == ("failed", "{}", '{"code": "interrupted", "ok": false}'),
       "load_all() recovers stuck 'running' rows (>120 s) as failed/interrupted with args wiped")
    http(BASE, "/phone/v1/turn/context", APP_TOK)

    # 3g. Round 2 item 9: two concurrent confirms of the same id from two threads at once
    m_race = asyncio.run(call_rivia("hello_mark", {"note": "race-once"}))
    marks_before_race = list(hello_marks())
    orig_mark_fn = connectors._TOOL_RUNNERS["hello_mark"]["fn"]
    race_calls = []

    def slow_mark(note: str = "ping") -> dict:
        race_calls.append(note)
        time.sleep(0.15)
        return orig_mark_fn(note=note)

    connectors._TOOL_RUNNERS["hello_mark"]["fn"] = slow_mark
    race_barrier = threading.Barrier(2)
    race_results = []

    def confirm_worker():
        race_barrier.wait(timeout=5)
        race_results.append(http(BASE, "/phone/v1/settings/connectors/confirm", APP_TOK,
                                 {"id": m_race["confirm_id"], "decision": "confirm"}))

    try:
        t_a = threading.Thread(target=confirm_worker)
        t_b = threading.Thread(target=confirm_worker)
        t_a.start()
        t_b.start()
        t_a.join(timeout=15)
        t_b.join(timeout=15)
    finally:
        connectors._TOOL_RUNNERS["hello_mark"]["fn"] = orig_mark_fn

    race_statuses = sorted(st for st, _ in race_results)
    ok(race_statuses == [200, 409] and len(race_calls) == 1
       and hello_marks() == marks_before_race + ["race-once"],
       "two concurrent confirms on the same id: exactly one runs fn (200), other gets 409: %s" % (race_results,))
    http(BASE, "/phone/v1/turn/context", APP_TOK)

    # 3h. Mood safety and no confirm/decline controls in registry tool text.
    ok(emo.read() == mood_before, "Confirm/decline/expiry never touched Rivia's mood")
    bad_mentions = [
        e.name for e in reg.all_entries()
        # needs_confirm is a rule type for the connector tool in the example.
        if any(w in (e.name + " " + e.description.replace('"type":"needs_confirm"', "")).lower()
               for w in ("confirm", "decline"))
    ]
    ok(not bad_mentions, "no registry tool name or description advertises confirm or decline: %s" % bad_mentions)

    # 3i. Locking again hides tool, changes tools_version, refuses direct call, and refuses+expires pending row at decide
    m_pre_lock = asyncio.run(call_rivia("hello_mark", {"note": "created-before-lock"}))
    ok(m_pre_lock.get("ok") is True and m_pre_lock.get("status") == "needs_confirm",
       "created pending row while hello_mark was unlocked")
    ver_unlocked_now = http(BASE, "/phone/v1/ping", APP_TOK)[1]["tools_version"]
    st_lk, r_lk = http(BASE, "/phone/v1/settings/connectors", APP_TOK,
                       {"connector": "hello", "tool": "hello_mark", "unlocked": False, "note": "re-lock"})
    ver_relocked = http(BASE, "/phone/v1/ping", APP_TOK)[1]["tools_version"]
    ok(st_lk == 200 and r_lk["ok"] is True and r_lk["unlocked"] is False
       and ver_relocked != ver_unlocked_now
       and "hello_mark" not in asyncio.run(list_tool_names())
       and asyncio.run(call_rivia("hello_mark", {"note": "after-lock"})) == {"ok": False, "code": "locked"},
       "re-locking hides hello_mark, changes tools_version, and refuses direct calls with code 'locked'")

    marks_before_lk = list(hello_marks())
    st_dlk, r_dlk = http(BASE, "/phone/v1/settings/connectors/confirm", APP_TOK,
                         {"id": m_pre_lock["confirm_id"], "decision": "confirm"})
    ok(st_dlk == 409 and r_dlk["ok"] is False and r_dlk["code"] == "locked"
       and hello_marks() == marks_before_lk,
       "confirming a pending row for a now-locked tool is refused with 409 locked without running fn: %s" % r_dlk)
    pcon_lk = connectors._pending_open()
    try:
        lk_row = pcon_lk.execute(
            "select state, args_json, result_json from connector_pending where id = ?", (m_pre_lock["confirm_id"],)
        ).fetchone()
    finally:
        pcon_lk.close()
    ok(lk_row == ("expired", "{}", '{"code": "locked", "ok": false}'),
       "now-locked pending row is marked expired with args wiped and compact locked result: %s" % (lk_row,))
    ok(http(BASE, "/phone/v1/screens/connectors/pending", APP_TOK)[1]["pending"] == [],
       "expired now-locked row no longer appears in screens/connectors/pending")
    http(BASE, "/phone/v1/turn/context", APP_TOK)

    # Re-unlock hello_mark for sections 4 and 5
    st_reul, _ = http(BASE, "/phone/v1/settings/connectors", APP_TOK,
                      {"connector": "hello", "tool": "hello_mark", "unlocked": True})
    ok(st_reul == 200, "re-unlocked hello_mark for mode-2 and Google tests")

    # =========================================================================
    print("4. Stored skill mode 2 runs hello_mark directly (levels plug-in proof)")
    # =========================================================================
    # First verify door='code' is clamped back to 1 by rivia_skills.read_modes()
    bcon = normal.db_open()
    try:
        skills.prepare(bcon)
        bcon.execute(
            "insert or replace into skill_modes(skill, mode, set_at, door, note) values (?,?,?,?,?)",
            ("tool:hello_mark", 2, FAKE_NOW[0], "code", "unauthorized"),
        )
    finally:
        bcon.close()
    ok(skills.read_modes().get("tool:hello_mark") == 1,
       "acting tool mode=2 from door='code' is clamped to 1 by rivia_skills")
    m_clamped = asyncio.run(call_rivia("hello_mark", {"note": "still-mode-1"}))
    ok(m_clamped.get("status") == "needs_confirm",
       "wrapper still requires Confirm when stored mode=2 had non-app_button door")
    http(BASE, "/phone/v1/settings/connectors/confirm", APP_TOK, {"id": m_clamped["confirm_id"], "decision": "decline"})

    # Now store mode=2 with door='app_button' (as the future levels UI will write)
    bcon = normal.db_open()
    try:
        bcon.execute(
            "insert or replace into skill_modes(skill, mode, set_at, door, note) values (?,?,?,?,?)",
            ("tool:hello_mark", 2, FAKE_NOW[0], "app_button", "jordan stepped up"),
        )
    finally:
        bcon.close()
    ok(skills.read_modes().get("tool:hello_mark") == 2,
       "acting tool mode=2 from door='app_button' is read as 2")
    m_mode2 = asyncio.run(call_rivia("hello_mark", {"note": "direct-mode-2"}))
    ok(m_mode2.get("ok") is True and m_mode2.get("marked") is True and "status" not in m_mode2
       and "log" not in m_mode2 and "direct-mode-2" in hello_marks(),
       "at stored mode 2, wrapper runs hello_mark directly without Confirm: %s" % m_mode2)

    # Restore mode 1
    bcon = normal.db_open()
    try:
        bcon.execute("delete from skill_modes where skill = 'tool:hello_mark'")
    finally:
        bcon.close()

    # =========================================================================
    print("5. kit.google_request, ContextVar wrong_connector, no Drive, no REQUIRED fallback, 401 refresh, 20s deadline")
    # =========================================================================
    # 5a. Round 2 item 6c: calling google_request outside a tool call or with mismatched connector returns wrong_connector
    st_out, rep_out = appkit.google_request(
        "hello", "GET", "https://www.googleapis.com/hello/v1/info", scopes=[HELLO_SCOPE]
    )
    ok(st_out == 0 and isinstance(rep_out, dict) and rep_out.get("code") == "wrong_connector",
       "google_request outside any tool call is refused with wrong_connector: %s" % (rep_out,))

    cv_other = connectors._CURRENT_CONNECTOR.set("with_tests")
    try:
        st_mis, rep_mis = appkit.google_request(
            "hello", "GET", "https://www.googleapis.com/hello/v1/info", scopes=[HELLO_SCOPE]
        )
    finally:
        connectors._CURRENT_CONNECTOR.reset(cv_other)
    ok(st_mis == 0 and isinstance(rep_mis, dict) and rep_mis.get("code") == "wrong_connector",
       "google_request with connector != current_connector is refused with wrong_connector: %s" % (rep_mis,))

    # 5b. Login trouble (missing token -> calendar_login_expired; corrupt token -> calendar_token)
    if os.path.exists(TOKEN_FILE):
        os.remove(TOKEN_FILE)
    cv_hello = connectors._CURRENT_CONNECTOR.set("hello")
    try:
        st_notok, rep_notok = appkit.google_request(
            "hello", "GET", "https://www.googleapis.com/hello/v1/info", scopes=[HELLO_SCOPE]
        )
        ok(st_notok == 0 and isinstance(rep_notok, dict) and rep_notok.get("code") == "calendar_login_expired",
           "missing Google token returns calendar_login_expired without raising: %s" % (rep_notok,))
        with open(TOKEN_FILE, "w", encoding="utf-8") as fh:
            fh.write("{not valid json")
        st_badtok, rep_badtok = appkit.google_request(
            "hello", "GET", "https://www.googleapis.com/hello/v1/info", scopes=[HELLO_SCOPE]
        )
        ok(st_badtok == 0 and isinstance(rep_badtok, dict) and rep_badtok.get("code") == "calendar_token",
           "corrupt Google token file returns calendar_token without raising: %s" % (rep_badtok,))
    finally:
        connectors._CURRENT_CONNECTOR.reset(cv_hello)

    # 5c. Token with REQUIRED only (missing HELLO_SCOPE) -> needs_google_permission (ok=True, code='needs_google_permission')
    google.save_tokens({
        "refresh_token": FAKE_REFRESH,
        "access_token": FAKE_ACCESS,
        "expiry": int(time.time()) + 3600,
        "scope": google.SCOPE_ALL,
        "token_type": "Bearer",
    })
    cv_hello = connectors._CURRENT_CONNECTOR.set("hello")
    try:
        st_miss, rep_miss = appkit.google_request(
            "hello", "GET", "https://www.googleapis.com/hello/v1/info", scopes=[HELLO_SCOPE]
        )
    finally:
        connectors._CURRENT_CONNECTOR.reset(cv_hello)
    ok(st_miss == 0 and rep_miss == {"ok": False, "code": "needs_google_permission", "scopes": [HELLO_SCOPE]},
       "google_request returns needs_google_permission when scope missing: %s" % (rep_miss,))

    cloud_miss = asyncio.run(call_rivia("hello_cloud", {"item": "greeting"}))
    ok(cloud_miss == {
        "ok": True,
        "status": "needs_google_permission",
        "connector": "hello",
        "scopes": [HELLO_SCOPE],
        "say": connectors.GOOGLE_PERM_SAY,
    }, "wrapper turns needs_google_permission into ok=True status reply for Gemini: %s" % cloud_miss)
    cloud_calls = tools.list_call_rows(limit=5, door="app", tool="hello_cloud")
    ok(cloud_calls and cloud_calls[0]["ok"] is True and cloud_calls[0]["code"] == "needs_google_permission",
       "needs_google_permission logged as ok=True with code='needs_google_permission': %s" % (cloud_calls[:1],))

    # Verify GET /phone/v1/screens/connectors shows hello.fake in google.missing
    st_scr0, scr0 = http(BASE, "/phone/v1/screens/connectors", APP_TOK)
    scr0_hello = [a for a in scr0["connectors"] if a["name"] == "hello"][0]
    ok(st_scr0 == 200 and scr0_hello["google"] == {"needs": [HELLO_SCOPE], "missing": [HELLO_SCOPE]},
       "screens/connectors reports hello.fake as missing when not granted: %s" % scr0_hello["google"])

    # 5d. Grant HELLO_SCOPE and test fake HTTP, timeouts, Drive blocks, no REQUIRED fallback, 401 refresh, 20s deadline
    google.save_tokens({
        "refresh_token": FAKE_REFRESH,
        "access_token": FAKE_ACCESS,
        "expiry": int(time.time()) + 3600,
        "scope": google.SCOPE_ALL + " " + HELLO_SCOPE,
        "token_type": "Bearer",
    })

    st_scr1, scr1 = http(BASE, "/phone/v1/screens/connectors", APP_TOK)
    scr1_hello = [a for a in scr1["connectors"] if a["name"] == "hello"][0]
    ok(st_scr1 == 200 and scr1_hello["google"] == {"needs": [HELLO_SCOPE], "missing": []}
       and scr1_hello["loaded"] is True and scr1_hello["error"] is None
       and scr1_hello["switch"] == {"id": "connector.hello", "state": "on"}
       and scr1_hello["remember"] == "details"
       and len(scr1_hello["tools"]) == 4
       and isinstance(scr1["pending_count"], int),
       "screens/connectors schema complete with missing=[] once granted: %s" % scr1_hello)
    scr1_dump = json.dumps(scr1)
    ok(FAKE_ACCESS not in scr1_dump and FAKE_REFRESH not in scr1_dump and "dentist-tue" not in scr1_dump,
       "screens/connectors never leaks tokens or tool args")

    api_seen = []
    orig_conn_http = google.CONNECTOR_HTTP
    orig_conn_mono = google.CONNECTOR_MONO
    orig_conn_budget = google.CONNECTOR_TOTAL_BUDGET_S
    try:
        def fake_api_ok(method, url, headers, data, connect_timeout, read_timeout):
            api_seen.append({
                "method": method, "url": url, "headers": dict(headers),
                "connect": connect_timeout, "read": read_timeout,
            })
            # Intentionally echo the token in response to prove scrubber strips it!
            return 200, {}, json.dumps({"value": "sunny", "echo": headers.get("Authorization", "")}).encode()

        google.CONNECTOR_HTTP = fake_api_ok
        err_cap = io.StringIO()
        with contextlib.redirect_stderr(err_cap):
            cloud_ok = asyncio.run(call_rivia("hello_cloud", {"item": "weather"}))
        ok(cloud_ok.get("ok") is True and cloud_ok["remote"]["value"] == "sunny" and "log" not in cloud_ok,
           "hello_cloud works with granted scope via fake HTTP: %s" % cloud_ok)
        ok(len(api_seen) == 1 and api_seen[0]["connect"] == 5 and api_seen[0]["read"] == 15
           and api_seen[0]["url"] == "https://www.googleapis.com/hello/v1/info?item=weather"
           and api_seen[0]["headers"].get("Authorization") == "Bearer " + FAKE_ACCESS,
           "google_request uses connect=5s, read=15s, encodes params, and sends Bearer internally")
        ok(FAKE_ACCESS not in json.dumps(cloud_ok) and FAKE_REFRESH not in json.dumps(cloud_ok)
           and FAKE_ACCESS not in err_cap.getvalue() and FAKE_REFRESH not in err_cap.getvalue(),
           "access/refresh tokens never appear in reply or logs even if server echoes them")

        # Verify ContextVar is also set during a confirmed acting tool run
        confirm_ctx_seen = []
        orig_mark_fn2 = connectors._TOOL_RUNNERS["hello_mark"]["fn"]

        def mark_with_google(note: str = "ping") -> dict:
            confirm_ctx_seen.append(connectors.current_connector())
            st_g, dat_g = appkit.google_request("hello", "GET", "https://www.googleapis.com/hello/v1/info",
                                                scopes=[HELLO_SCOPE])
            confirm_ctx_seen.append((st_g, isinstance(dat_g, dict) and dat_g.get("value")))
            return orig_mark_fn2(note=note)

        connectors._TOOL_RUNNERS["hello_mark"]["fn"] = mark_with_google
        try:
            m_cf_ctx = asyncio.run(call_rivia("hello_mark", {"note": "cf-google"}))
            st_cf_g, _ = http(BASE, "/phone/v1/settings/connectors/confirm", APP_TOK,
                              {"id": m_cf_ctx["confirm_id"], "decision": "confirm"})
        finally:
            connectors._TOOL_RUNNERS["hello_mark"]["fn"] = orig_mark_fn2
        ok(st_cf_g == 200 and confirm_ctx_seen == ["hello", (200, "sunny")] and connectors.current_connector() is None,
           "confirmed acting run sets current_connector ContextVar for google_request and resets afterward: %s" % (confirm_ctx_seen,))
        http(BASE, "/phone/v1/turn/context", APP_TOK)

        # Verify ContextVar is ALSO set during summary_fn (mode 1) so summary_fn can call kit.google_request (fake HTTP)
        summary_ctx_seen = []
        orig_mark_sfn = connectors._TOOL_RUNNERS["hello_mark"]["summary_fn"]

        def summary_with_google(note: str = "ping") -> str:
            summary_ctx_seen.append(connectors.current_connector())
            st_s, dat_s = appkit.google_request("hello", "GET", "https://www.googleapis.com/hello/v1/info",
                                                scopes=[HELLO_SCOPE])
            summary_ctx_seen.append((st_s, isinstance(dat_s, dict) and dat_s.get("value")))
            val = dat_s.get("value") if isinstance(dat_s, dict) else "?"
            return "Add hello mark '%s' (%s)" % (note, val)

        connectors._TOOL_RUNNERS["hello_mark"]["summary_fn"] = summary_with_google
        try:
            m_sum_ctx = asyncio.run(call_rivia("hello_mark", {"note": "sum-google"}))
            http(BASE, "/phone/v1/settings/connectors/confirm", APP_TOK,
                 {"id": m_sum_ctx["confirm_id"], "decision": "decline"})
        finally:
            connectors._TOOL_RUNNERS["hello_mark"]["summary_fn"] = orig_mark_sfn
        ok(m_sum_ctx.get("ok") is True and m_sum_ctx.get("status") == "needs_confirm"
           and m_sum_ctx.get("summary") == "Add hello mark 'sum-google' (sunny)"
           and summary_ctx_seen == ["hello", (200, "sunny")] and connectors.current_connector() is None,
           "summary_fn sets current_connector ContextVar so kit.google_request is NOT refused as wrong_connector: %s %s"
           % (summary_ctx_seen, m_sum_ctx))
        http(BASE, "/phone/v1/turn/context", APP_TOK)

        # Verify per-tool needs_scopes:
        #   - mode 1 + missing scope -> needs_google_permission and NO pending row
        #   - mode 1 + granted scope -> needs_confirm (1 pending row)
        #   - decide_pending when scope revoked in between -> returns status='needs_google_permission' + scopes
        orig_mark_ns = list(connectors._TOOL_RUNNERS["hello_mark"].get("needs_scopes") or ())
        orig_mark_sfn2 = connectors._TOOL_RUNNERS["hello_mark"]["summary_fn"]
        sfn_calls = []

        def tracked_mark_summary(note: str = "ping") -> str:
            sfn_calls.append(note)
            return orig_mark_sfn2(note=note)

        connectors._TOOL_RUNNERS["hello_mark"]["needs_scopes"] = [HELLO_SCOPE]
        connectors._TOOL_RUNNERS["hello_mark"]["summary_fn"] = tracked_mark_summary
        try:
            # While hello_mark is locked, direct call returns 'locked' (NOT needs_google_permission) and makes NO Google call
            api_seen_pre = len(api_seen)
            http(BASE, "/phone/v1/settings/connectors", APP_TOK,
                 {"connector": "hello", "tool": "hello_mark", "unlocked": False})
            m_lk_g = asyncio.run(call_rivia("hello_mark", {"note": "locked-no-google"}))
            ok(m_lk_g == {"ok": False, "code": "locked"} and len(api_seen) == api_seen_pre and not sfn_calls,
               "locked acting tool with needs_scopes returns 'locked' and makes zero Google calls: %s" % m_lk_g)
            http(BASE, "/phone/v1/settings/connectors", APP_TOK,
                 {"connector": "hello", "tool": "hello_mark", "unlocked": True})

            # Missing scope: REQUIRED only (no HELLO_SCOPE)
            google.save_tokens({
                "refresh_token": FAKE_REFRESH,
                "access_token": FAKE_ACCESS,
                "expiry": int(time.time()) + 3600,
                "scope": google.SCOPE_ALL,
                "token_type": "Bearer",
            })
            pnd_before = len(connectors.list_pending())
            m_miss_pre = asyncio.run(call_rivia("hello_mark", {"note": "no-scope-yet"}))
            pnd_after = len(connectors.list_pending())
            ok(m_miss_pre == {
                "ok": True,
                "status": "needs_google_permission",
                "connector": "hello",
                "scopes": [HELLO_SCOPE],
                "say": connectors.GOOGLE_PERM_SAY,
            } and pnd_after == pnd_before and not sfn_calls,
               "mode 1 + missing needs_scopes gives needs_google_permission and creates NO pending row: %s"
               % (m_miss_pre,))

            # Granted scope: returns needs_confirm and creates 1 pending row
            google.save_tokens({
                "refresh_token": FAKE_REFRESH,
                "access_token": FAKE_ACCESS,
                "expiry": int(time.time()) + 3600,
                "scope": google.SCOPE_ALL + " " + HELLO_SCOPE,
                "token_type": "Bearer",
            })
            m_grant_pre = asyncio.run(call_rivia("hello_mark", {"note": "has-scope-now"}))
            ok(m_grant_pre.get("ok") is True and m_grant_pre.get("status") == "needs_confirm"
               and isinstance(m_grant_pre.get("confirm_id"), str) and sfn_calls == ["has-scope-now"],
               "mode 1 + granted needs_scopes gives needs_confirm: %s" % (m_grant_pre,))

            # Revoke scope between needs_confirm and decide_pending -> confirm returns status + scopes
            google.save_tokens({
                "refresh_token": FAKE_REFRESH,
                "access_token": FAKE_ACCESS,
                "expiry": int(time.time()) + 3600,
                "scope": google.SCOPE_ALL,
                "token_type": "Bearer",
            })
            marks_before_rev = list(hello_marks())
            st_rev, rep_rev = http(BASE, "/phone/v1/settings/connectors/confirm", APP_TOK,
                                   {"id": m_grant_pre["confirm_id"], "decision": "confirm"})
            ok(st_rev == 200 and rep_rev.get("ok") is True and rep_rev.get("state") == "failed"
               and rep_rev.get("status") == "needs_google_permission"
               and rep_rev.get("scopes") == [HELLO_SCOPE]
               and hello_marks() == marks_before_rev,
               "decide_pending hitting a missing scope returns status + scopes without running fn: %s" % (rep_rev,))
        finally:
            connectors._TOOL_RUNNERS["hello_mark"]["needs_scopes"] = orig_mark_ns
            connectors._TOOL_RUNNERS["hello_mark"]["summary_fn"] = orig_mark_sfn2
            google.save_tokens({
                "refresh_token": FAKE_REFRESH,
                "access_token": FAKE_ACCESS,
                "expiry": int(time.time()) + 3600,
                "scope": google.SCOPE_ALL + " " + HELLO_SCOPE,
                "token_type": "Bearer",
            })
        http(BASE, "/phone/v1/turn/context", APP_TOK)

        # 5e. Bad URLs, Drive URLs (item 6a), undeclared scopes & no REQUIRED fallback (item 6b)
        cv_hello = connectors._CURRENT_CONNECTOR.set("hello")
        try:
            for bad_url in (
                "https://evil.example/v1/info",
                "http://www.googleapis.com/hello/v1/info",
                "https://www.googleapis.com.evil.com/hello/v1/info",
                "https://www.googleapis.com@evil.com/hello/v1/info",
                "https://www.googleapis.com/hello/v1/info\r\nX-Injected: 1",
                "https://www.googleapis.com/drive/v3/files",
                "https://www.googleapis.com/upload/drive/v3/files",
                "https://www.googleapis.com/calendar/../drive/v3/files",
                "https://www.googleapis.com/%64rive/v3/files",
            ):
                st_u, rep_u = appkit.google_request("hello", "GET", bad_url, scopes=[HELLO_SCOPE])
                ok(st_u == 0 and isinstance(rep_u, dict) and rep_u.get("code") == "bad_url",
                   "refuses disallowed/Drive URL %r" % bad_url)

            # Undeclared scope AND REQUIRED scopes (calendar.events.readonly, drive.file) are refused when not in manifest
            for bad_scope in (
                "https://www.googleapis.com/auth/gmail.readonly",
                google.SCOPE_READ,
                google.SCOPE_DRIVE_FILE,
            ):
                st_us, rep_us = appkit.google_request(
                    "hello", "GET", "https://www.googleapis.com/calendar/v3/calendars/primary/events",
                    scopes=[bad_scope],
                )
                ok(st_us == 0 and isinstance(rep_us, dict) and rep_us.get("code") == "undeclared_scope",
                   "refuses undeclared/REQUIRED/Drive scope %r: %s" % (bad_scope, rep_us))

            # 5f. 401 refreshes ONCE and retries ONCE
            TOKEN_HITS.clear()
            calls_401 = []

            def fake_api_401_once(method, url, headers, data, connect_timeout, read_timeout):
                calls_401.append(headers.get("Authorization"))
                if len(calls_401) == 1:
                    return 401, {}, b'{"error": "unauthorized"}'
                return 200, {}, b'{"refreshed": true}'

            google.CONNECTOR_HTTP = fake_api_401_once
            st_rf, rep_rf = appkit.google_request(
                "hello", "GET", "https://www.googleapis.com/hello/v1/info", scopes=[HELLO_SCOPE]
            )
            ok(st_rf == 200 and rep_rf == {"refreshed": True} and len(TOKEN_HITS) == 1
               and calls_401 == ["Bearer " + FAKE_ACCESS, "Bearer " + FAKE_ACCESS_2],
               "401 refreshes once and retries once with new token")

            # 5g. Second 401 after refresh stops (never loops) and returns 401 calendar_login_expired
            TOKEN_HITS.clear()
            calls_401_twice = []

            def fake_api_401_always(method, url, headers, data, connect_timeout, read_timeout):
                calls_401_twice.append(headers.get("Authorization"))
                return 401, {}, b'{"error": "still unauthorized"}'

            google.CONNECTOR_HTTP = fake_api_401_always
            st_rf2, rep_rf2 = appkit.google_request(
                "hello", "GET", "https://www.googleapis.com/hello/v1/info", scopes=[HELLO_SCOPE]
            )
            ok(st_rf2 == 401 and isinstance(rep_rf2, dict) and rep_rf2.get("code") == "calendar_login_expired"
               and len(TOKEN_HITS) == 1 and len(calls_401_twice) == 2,
               "persistent 401 refreshes at most once and returns 401 calendar_login_expired")

            # 5h. Round 2 item 7: overall 20 s deadline across refresh + retry (tested with slow fake)
            ok(google.CONNECTOR_TOTAL_BUDGET_S == 20.0, "default CONNECTOR_TOTAL_BUDGET_S is 20.0 s")
            # Slow fake advancing fake monotonic clock past 20 s during first 401 + refresh
            mono_t = [1000.0]
            google.CONNECTOR_MONO = lambda: mono_t[0]
            slow_calls = []

            def fake_api_slow_401(method, url, headers, data, connect_timeout, read_timeout):
                slow_calls.append((connect_timeout, read_timeout))
                mono_t[0] += 13.0
                return 401, {}, b'{"error": "unauthorized"}'

            orig_refresh = google.refresh_access

            def fake_slow_refresh(tokens, **kw):
                slow_calls.append(("refresh", kw.get("timeout")))
                mono_t[0] += 9.0
                return dict(tokens, access_token=FAKE_ACCESS_2, expiry=int(time.time()) + 3600)

            google.CONNECTOR_HTTP = fake_api_slow_401
            google.refresh_access = fake_slow_refresh
            try:
                st_to, rep_to = appkit.google_request(
                    "hello", "GET", "https://www.googleapis.com/hello/v1/info", scopes=[HELLO_SCOPE]
                )
            finally:
                google.refresh_access = orig_refresh
                google.CONNECTOR_MONO = orig_conn_mono
            ok(st_to == 0 and isinstance(rep_to, dict) and rep_to.get("code") == "timeout"
               and len(slow_calls) == 2 and slow_calls[1] == ("refresh", 7.0),
               "overall 20s deadline clamps refresh timeout to remaining 7s and stops before retry: %s %s"
               % (rep_to, slow_calls))

            # Also test real wall-clock slow sleep with tightened budget (0.2 s)
            google.CONNECTOR_TOTAL_BUDGET_S = 0.2

            def fake_api_real_sleep(method, url, headers, data, connect_timeout, read_timeout):
                time.sleep(0.25)
                return 401, {}, b'{"error": "unauthorized"}'

            google.CONNECTOR_HTTP = fake_api_real_sleep
            TOKEN_HITS.clear()
            st_to2, rep_to2 = appkit.google_request(
                "hello", "GET", "https://www.googleapis.com/hello/v1/info", scopes=[HELLO_SCOPE]
            )
            ok(st_to2 == 0 and isinstance(rep_to2, dict) and rep_to2.get("code") == "timeout" and len(TOKEN_HITS) == 0,
               "slow fake exceeding overall budget skips refresh and returns timeout: %s" % (rep_to2,))
            google.CONNECTOR_TOTAL_BUDGET_S = orig_conn_budget

            # 5h2. Calendar round 2: optional per-request timeout_s (default and max 20 s, min 1 s)
            ok(google.clamp_connector_timeout(None) == 20.0 and google.clamp_connector_timeout(8) == 8.0
               and google.clamp_connector_timeout(11) == 11.0 and google.clamp_connector_timeout(500) == 20.0
               and google.clamp_connector_timeout(0) == 1.0 and google.clamp_connector_timeout(-3) == 1.0
               and google.clamp_connector_timeout("x") == 20.0 and google.clamp_connector_timeout(True) == 20.0
               and google.clamp_connector_timeout(float("nan")) == 20.0,
               "timeout_s is clamped to 1..20 s with a 20 s default")
            mono_t2 = [2000.0]
            google.CONNECTOR_MONO = lambda: mono_t2[0]
            to_calls = []

            def fake_api_401_2s(method, url, headers, data, connect_timeout, read_timeout):
                to_calls.append((connect_timeout, read_timeout))
                mono_t2[0] += 2.0
                return 401, {}, b'{"error": "unauthorized"}'

            def fake_refresh_2s(tokens, **kw):
                to_calls.append(("refresh", kw.get("timeout")))
                mono_t2[0] += 2.0
                return dict(tokens, access_token=FAKE_ACCESS_2, expiry=int(time.time()) + 3600)

            google.CONNECTOR_HTTP = fake_api_401_2s
            google.refresh_access = fake_refresh_2s
            try:
                st_t3, rep_t3 = appkit.google_request(
                    "hello", "GET", "https://www.googleapis.com/hello/v1/info", scopes=[HELLO_SCOPE], timeout_s=3)
            finally:
                google.refresh_access = orig_refresh
                google.CONNECTOR_MONO = orig_conn_mono
            ok(st_t3 == 0 and isinstance(rep_t3, dict) and rep_t3.get("code") == "timeout"
               and to_calls[0][0] <= 3 and to_calls[1] == ("refresh", 1.0) and len(to_calls) == 2,
               "timeout_s=3 is the overall deadline: refresh gets the 1.0 s left and no retry follows: %s" % to_calls)

            # 5i. Exhaustive check: NO public function in rivia_appkit returns a value containing any fake token
            google.CONNECTOR_HTTP = fake_api_ok
            kit_outputs = [
                appkit.connector_dir("hello"),
                appkit.switch_on("hello"),
                str(appkit.now()),
                appkit.today(),
                appkit.ok(x=1),
                appkit.fail("c", "m"),
                appkit.google_request("hello", "GET", "https://www.googleapis.com/hello/v1/info", scopes=[HELLO_SCOPE]),
            ]
            all_kit_str = json.dumps(kit_outputs, default=str)
            ok(all(tok not in all_kit_str for tok in (FAKE_ACCESS, FAKE_ACCESS_2, FAKE_REFRESH)),
               "no kit function returns any value containing the fake access or refresh token")
        finally:
            connectors._CURRENT_CONNECTOR.reset(cv_hello)
    finally:
        google.CONNECTOR_HTTP = orig_conn_http
        google.CONNECTOR_MONO = orig_conn_mono
        google.CONNECTOR_TOTAL_BUDGET_S = orig_conn_budget

    # =========================================================================
    print("6. Dream rendering and context_view 'Earlier today' on real wrapper tool rows")
    # =========================================================================
    g_day = dream.gather(time.time() + 86400)
    ptext, _ = dream.prompt_text(g_day)
    ok("Rivia used Hello: Added hello mark 'dentist-tue'." in ptext,
       "dream renders wrapper-written tool row as 'Rivia used Hello: ...'")
    t_events = [e for e in g_day["events"] if e["kind"] == "tool"]
    ok(bool(t_events), "dream gathered tool rows from today.db")
    dream_ans = {
        "new": [], "updates": [], "replaces": [], "forgets": [], "questions": [], "answered_questions": [],
        "report": ["Hello app ran fine."],
        "reply_grades": [],
        "tool_grades": [{"event_id": t_events[0]["id"], "tool": "hello_mark", "right": "yes", "why": ""}],
        "how_she_did": ["Used Hello cleanly."],
    }
    ok(dream.check(dream_ans, g_day) == [], "dream tool_grades accepts wrapper-written tool row event_id")

    tcon = memory.today_open()
    try:
        memory.add_event(tcon, "message", "Did we record the dentist mark earlier?", at=time.time(), message_id="m-dent-q")
    finally:
        tcon.close()
    ctx = mapp.context_view("m-dent-q", now=time.time(), record=False, limit=8000)
    ok("Earlier today" in ctx["text"] and "dentist-tue" in ctx["text"],
       "context_view Earlier today includes wrapper-written tool row")

    # =========================================================================
    print("7. summary_fn loader validation (missing callable, bad signature, async)")
    # =========================================================================
    bad_sum_root = os.path.join(TMP, "bad_summary_apps")
    BAD_SUM_CASES = [
        ("missing_fn", "import rivia_appkit as kit\ndef act(x: str) -> dict:\n    return kit.ok()\n", "summary_fn"),
        ("bad_sig", "import rivia_appkit as kit\ndef act(x: str) -> dict:\n    return kit.ok()\ndef act_sum(y: str) -> str:\n    return y\n", "signature"),
        ("async_sum", "import rivia_appkit as kit\ndef act(x: str) -> dict:\n    return kit.ok()\nasync def act_sum(x: str) -> str:\n    return x\n", "sync"),
    ]
    for cname, csrc, expect_frag in BAD_SUM_CASES:
        aname = "bs_" + cname
        adir = os.path.join(bad_sum_root, aname)
        os.makedirs(adir, exist_ok=True)
        with open(os.path.join(adir, "mod.py"), "w", encoding="utf-8") as fh:
            fh.write(csrc)
        with open(os.path.join(adir, "manifest.json"), "w", encoding="utf-8") as fh:
            json.dump({
                "name": aname, "label": aname, "version": "0.1.0", "description": "bad summary_fn test",
                "switch_title": aname, "module": "mod.py", "remember_default": "none", "google_scopes": [],
                "tools": [{
                    "name": aname + "_act", "fn": "act", "summary_fn": "act_sum", "kind": "acts",
                    "time_budget_s": 5, "description": "acting test", "summary": "act",
                }],
            }, fh)

    os.environ["RIVIA_CONNECTORS_DIR"] = bad_sum_root
    bs_loaded = {a["name"]: a for a in connectors.load_all()}
    for cname, _src, expect_frag in BAD_SUM_CASES:
        rec = bs_loaded["bs_" + cname]
        ok(rec["ok"] is False and expect_frag in (rec["error"] or "").lower(),
           "loader refuses bad summary_fn case %s (%s)" % (cname, rec["error"]))
    os.environ["RIVIA_CONNECTORS_DIR"] = FIXTURE_CONNECTORS
    connectors.load_all()

    # =========================================================================
    print("8. connector_pending retention cap (7 days / 200 decided rows; never prunes pending or running)")
    # =========================================================================
    base_t = FAKE_NOW[0] + 10_000.0
    pcon = connectors._pending_open()
    try:
        pcon.execute("delete from connector_pending")
        # 1 old pending row (>7 days), 1 old running row (>7 days), 1 old decided row (>7 days), and 205 fresh decided rows
        pcon.execute(
            "insert into connector_pending(id, connector, tool, args_json, summary, created_at, expires_at, state, "
            "result_json, decided_at, reported_at, started_at) values (?,?,?,?,?,?,?,?,?,?,?,?)",
            ("p_open_old", "hello", "hello_mark", '{"note":"keep"}', "open-old",
             base_t - 8 * 86400, base_t + 600, "pending", None, None, None, None),
        )
        pcon.execute(
            "insert into connector_pending(id, connector, tool, args_json, summary, created_at, expires_at, state, "
            "result_json, decided_at, reported_at, started_at) values (?,?,?,?,?,?,?,?,?,?,?,?)",
            ("p_run_old", "hello", "hello_mark", '{"note":"keep"}', "run-old",
             base_t - 8 * 86400, base_t + 600, "running", None, None, None, base_t),
        )
        pcon.execute(
            "insert into connector_pending(id, connector, tool, args_json, summary, created_at, expires_at, state, "
            "result_json, decided_at, reported_at, started_at) values (?,?,?,?,?,?,?,?,?,?,?,?)",
            ("p_dec_ancient", "hello", "hello_mark", "{}", "ancient-decided",
             base_t - 8 * 86400, base_t - 8 * 86400 + 600, "confirmed", '{"code": null, "ok": true}',
             base_t - 8 * 86400, base_t - 8 * 86400, None),
        )
        for idx in range(205):
            pcon.execute(
                "insert into connector_pending(id, connector, tool, args_json, summary, created_at, expires_at, state, "
                "result_json, decided_at, reported_at, started_at) values (?,?,?,?,?,?,?,?,?,?,?,?)",
                ("p_dec_%03d" % idx, "hello", "hello_mark", "{}", "dec-%d" % idx,
                 base_t + idx, base_t + idx + 600, "confirmed", '{"code": null, "ok": true}',
                 base_t + idx, base_t + idx, None),
            )
        connectors._prune_pending(pcon, base_t + 300)
        dec_cnt = pcon.execute(
            "select count(*) from connector_pending where state in ('confirmed','declined','expired','failed')"
        ).fetchone()[0]
        has_open = pcon.execute("select 1 from connector_pending where id = 'p_open_old'").fetchone()
        has_run = pcon.execute("select 1 from connector_pending where id = 'p_run_old'").fetchone()
        has_ancient = pcon.execute("select 1 from connector_pending where id = 'p_dec_ancient'").fetchone()
    finally:
        pcon.close()
    ok(dec_cnt == 200 and has_open is not None and has_run is not None and has_ancient is None,
       "prune keeps at most 200 decided rows (<7d) and NEVER deletes open pending or running rows (dec=%d)" % dec_cnt)

    # =========================================================================
    print("9. Taint rule: untrusted_output validation, Hub/screens view, 10-min Confirm override on mode-2 acting tool")
    # =========================================================================
    # 9a. Manifest validation accepts bool untrusted_output (default False) and rejects non-bools
    ut_root = os.path.join(TMP, "untrusted_connectors")
    ut_dir = os.path.join(ut_root, "ut_reader")
    os.makedirs(ut_dir, exist_ok=True)
    with open(os.path.join(ut_dir, "mod.py"), "w", encoding="utf-8") as fh:
        fh.write(
            "import rivia_appkit as kit\n"
            "def read_mail() -> dict:\n    return kit.ok(email_text='hi')\n"
            "def clean_read() -> dict:\n    return kit.ok(info='safe')\n"
        )
    ut_manifest = {
        "name": "ut_reader",
        "label": "Untrusted Reader",
        "version": "1.0.0",
        "description": "Tests untrusted_output manifest flag.",
        "switch_title": "Untrusted Reader connector",
        "module": "mod.py",
        "remember_default": "note",
        "google_scopes": [],
        "tools": [
            {
                "name": "ut_reader_read",
                "fn": "read_mail",
                "kind": "reads",
                "time_budget_s": 5,
                "description": "Untrusted reader tool.",
                "summary": "read untrusted text",
                "untrusted_output": True,
            },
            {
                "name": "ut_reader_clean",
                "fn": "clean_read",
                "kind": "reads",
                "time_budget_s": 5,
                "description": "Ordinary reader tool.",
                "summary": "read clean text",
            },
        ],
    }
    with open(os.path.join(ut_dir, "manifest.json"), "w", encoding="utf-8") as fh:
        json.dump(ut_manifest, fh)

    norm_ut = connectors.validate_manifest(ut_manifest, ut_dir)
    ok(norm_ut["tools"][0]["untrusted_output"] is True and norm_ut["tools"][1]["untrusted_output"] is False,
       "validate_manifest preserves untrusted_output=True and defaults omitted key to False")

    for bad_ut in ("true", 1, None, ["yes"]):
        bad_m = json.loads(json.dumps(ut_manifest))
        bad_m["tools"][0]["untrusted_output"] = bad_ut
        threw_ut = False
        try:
            connectors.validate_manifest(bad_m, ut_dir)
        except ValueError as e:
            threw_ut = "untrusted_output" in str(e)
        ok(threw_ut, "validate_manifest rejects non-bool untrusted_output=%r" % (bad_ut,))

    # 9b. Hub (loaded / parts.connectors) and screens/connectors view show untrusted_output per tool
    os.environ["RIVIA_CONNECTORS_DIR"] = ut_root
    ut_loaded = {a["name"]: a for a in connectors.load_all()}
    ok(ut_loaded["ut_reader"]["ok"] is True
       and ut_loaded["ut_reader"]["untrusted_output"] == {
           "ut_reader_read": True,
           "ut_reader_clean": False,
       },
       "Hub loaded() reports untrusted_output per tool: %s" % ut_loaded["ut_reader"])
    ut_scr_st, ut_scr = http(BASE, "/phone/v1/screens/connectors", APP_TOK)
    ut_scr_tools = {
        t["name"]: t["untrusted_output"]
        for t in [a for a in ut_scr["connectors"] if a["name"] == "ut_reader"][0]["tools"]
    }
    ok(ut_scr_st == 200 and ut_scr_tools == {"ut_reader_read": True, "ut_reader_clean": False},
       "GET /phone/v1/screens/connectors reports untrusted_output per tool: %s" % ut_scr_tools)

    # Restore fixture connectors for real MCP end-to-end taint flow across two connectors (with_tests -> hello)
    os.environ["RIVIA_CONNECTORS_DIR"] = FIXTURE_CONNECTORS
    connectors.load_all()
    connectors.clear_taint()

    # Hub status via /hub/v1/mcp also carries untrusted_output per tool
    async def hub_status():
        async with Client(BASE + "/hub/v1/mcp", auth=ADMIN_TOK) as hc:
            return (await hc.call_tool("status", {}, raise_on_error=False)).structured_content or {}

    hub_st_t = asyncio.run(hub_status())
    hub_hello_t = [a for a in hub_st_t["parts"]["connectors"] if a["name"] == "hello"][0]
    ok(hub_hello_t.get("untrusted_output") == {
        "hello_greet": False,
        "hello_mark": False,
        "hello_peek": False,
        "hello_cloud": False,
    }, "Hub status parts.connectors includes per-tool untrusted_output booleans: %s" % hub_hello_t)

    # 9c. Set hello_mark to stored mode 2 (door='app_button') and mark with_tests_echo as untrusted_output=True
    toggles.set_switch("connector.hello", True, door="app_button", note="taint test")
    toggles.set_switch("connector.with_tests", True, door="app_button", note="taint test")
    connector_settings.set_unlocked("hello", "hello_mark", True, door="app_button", note="taint test")
    bcon_t = normal.db_open()
    try:
        skills.prepare(bcon_t)
        bcon_t.execute(
            "insert or replace into skill_modes(skill, mode, set_at, door, note) values (?,?,?,?,?)",
            ("tool:hello_mark", 2, FAKE_NOW[0], "app_button", "taint test mode 2"),
        )
    finally:
        bcon_t.close()

    orig_wt_untrusted = connectors._TOOL_RUNNERS["with_tests_echo"]["untrusted_output"]
    orig_wt_fn = connectors._TOOL_RUNNERS["with_tests_echo"]["fn"]
    try:
        connectors._TOOL_RUNNERS["with_tests_echo"]["untrusted_output"] = True

        # Before any untrusted read, hello_mark at stored mode 2 runs directly
        marks_pre_taint = list(hello_marks())
        m_pre_t = asyncio.run(call_rivia("hello_mark", {"note": "before-taint"}))
        ok(m_pre_t.get("ok") is True and m_pre_t.get("marked") is True and "status" not in m_pre_t
           and hello_marks() == marks_pre_taint + ["before-taint"],
           "before tainted read, mode-2 hello_mark runs directly: %s" % m_pre_t)

        # Failed untrusted read (ok=False) does NOT set taint
        connectors._TOOL_RUNNERS["with_tests_echo"]["fn"] = lambda word="ok": appkit.fail("bad_input", "nope")
        r_fail_ut = asyncio.run(call_rivia("with_tests_echo", {"word": "fail"}))
        ok(r_fail_ut.get("ok") is False and connectors.is_tainted() is False,
           "failed untrusted_output tool call does NOT trigger taint")
        connectors._TOOL_RUNNERS["with_tests_echo"]["fn"] = orig_wt_fn

        # Successful untrusted read in with_tests sets process-wide taint at t0
        t0_taint = FAKE_NOW[0]
        r_ok_ut = asyncio.run(call_rivia("with_tests_echo", {"word": "email-data"}))
        ok(r_ok_ut.get("ok") is True and connectors.is_tainted() is True,
           "successful untrusted_output read triggers taint: %s" % r_ok_ut)

        # Immediately after tainted read: hello_mark (different connector, stored mode 2!) MUST go to Confirm with prefix
        marks_during = list(hello_marks())
        m_tainted = asyncio.run(call_rivia("hello_mark", {"note": "from-email"}))
        ok(m_tainted.get("ok") is True and m_tainted.get("status") == "needs_confirm"
           and m_tainted.get("summary") == "(after reading outside text) Add hello mark 'from-email'"
           and hello_marks() == marks_during,
           "after tainted read, mode-2 acting tool of another connector goes to Confirm with '(after reading outside text) ' prefix: %s"
           % m_tainted)

        # Pending screen shows the prefixed summary; tapping Confirm runs it cleanly
        st_tp, r_tp = http(BASE, "/phone/v1/screens/connectors/pending", APP_TOK)
        tp_match = [p for p in r_tp.get("pending") or [] if p["id"] == m_tainted["confirm_id"]]
        ok(st_tp == 200 and len(tp_match) == 1
           and tp_match[0]["summary"] == "(after reading outside text) Add hello mark 'from-email'",
           "pending screen shows '(after reading outside text) ' prefixed summary")
        st_tcf, r_tcf = http(BASE, "/phone/v1/settings/connectors/confirm", APP_TOK,
                             {"id": m_tainted["confirm_id"], "decision": "confirm"})
        ok(st_tcf == 200 and r_tcf.get("state") == "confirmed"
           and hello_marks() == marks_during + ["from-email"],
           "Confirm tap executes tainted pending action cleanly")

        # At t0 + 599 s (still under 10 min): mode-2 acting tool STILL goes to Confirm with prefix
        FAKE_NOW[0] = t0_taint + 599.0
        m_still_t = asyncio.run(call_rivia("hello_mark", {"note": "still-tainted"}))
        ok(m_still_t.get("ok") is True and m_still_t.get("status") == "needs_confirm"
           and (m_still_t.get("summary") or "").startswith("(after reading outside text) "),
           "at 9m59s after tainted read, mode-2 acting tool still forced to Confirm: %s" % m_still_t)
        http(BASE, "/phone/v1/settings/connectors/confirm", APP_TOK,
             {"id": m_still_t["confirm_id"], "decision": "decline"})

        # A LOCKED acting tool still answers 'locked' (not needs_confirm) while tainted, and writes nothing
        connector_settings.set_unlocked("hello", "hello_mark", False, door="app_button", note="taint-lock test")
        marks_lk_t = list(hello_marks())
        m_lock_t = asyncio.run(call_rivia("hello_mark", {"note": "locked-while-tainted"}))
        ok(connectors.is_tainted() is True and m_lock_t == {"ok": False, "code": "locked"}
           and hello_marks() == marks_lk_t,
           "locked acting tool still answers {ok: False, code: 'locked'} while tainted, no side effect: %s" % m_lock_t)
        connector_settings.set_unlocked("hello", "hello_mark", True, door="app_button", note="taint-lock test restore")

        # At t0 + 600 s (10 minutes later on fake clock): taint expires and mode-2 acting tool runs directly again!
        FAKE_NOW[0] = t0_taint + 600.0
        marks_post = list(hello_marks())
        m_after_10m = asyncio.run(call_rivia("hello_mark", {"note": "after-10-min"}))
        ok(connectors.is_tainted() is False
           and m_after_10m.get("ok") is True and m_after_10m.get("marked") is True
           and "status" not in m_after_10m
           and hello_marks() == marks_post + ["after-10-min"],
           "10 minutes later (fake clock), taint clears and mode-2 acting tool runs directly again: %s" % m_after_10m)

        # 9d. Reply-driven untrusted=True starts taint even when manifest untrusted_output=False
        connectors._TOOL_RUNNERS["with_tests_echo"]["untrusted_output"] = False
        connectors.clear_taint()
        connectors._TOOL_RUNNERS["with_tests_echo"]["fn"] = lambda word="ok": appkit.ok(
            echo=word, untrusted=True, source="calendar_invite"
        )
        t_rep_0 = FAKE_NOW[0]
        r_dyn_ut = asyncio.run(call_rivia("with_tests_echo", {"word": "invite-title"}))
        ok(r_dyn_ut.get("ok") is True and r_dyn_ut.get("untrusted") is True
           and connectors.is_tainted() is True
           and (taint.since(t_rep_0) or {}).get("source") == "calendar_invite",
           "reply with top-level untrusted=True starts taint with its source even when manifest flag is False: %s"
           % (taint.since(t_rep_0),))
        m_dyn_t = asyncio.run(call_rivia("hello_mark", {"note": "after-dyn-taint"}))
        ok(m_dyn_t.get("ok") is True and m_dyn_t.get("status") == "needs_confirm",
           "reply-driven taint forces mode-2 connector acting tool to Confirm")
        http(BASE, "/phone/v1/settings/connectors/confirm", APP_TOK, {"id": m_dyn_t["confirm_id"], "decision": "decline"})

        # T253: a refusal can carry text from a file or an email too (clash, read_first). It says so with untrusted=True and counts.
        connectors.clear_taint()
        connectors._TOOL_RUNNERS["with_tests_echo"]["fn"] = lambda word="ok": {
            "ok": False, "code": "bad_input", "untrusted": True, "source": "calendar_invite"
        }
        r_dyn_fail = asyncio.run(call_rivia("with_tests_echo", {"word": "err"}))
        ok(r_dyn_fail.get("ok") is False and connectors.is_tainted() is True,
           "a refusal that carries outside text (untrusted=True) starts taint")
        connectors.clear_taint()
        connectors._TOOL_RUNNERS["with_tests_echo"]["fn"] = lambda word="ok": {"ok": False, "code": "bad_input"}
        r_dyn_plain = asyncio.run(call_rivia("with_tests_echo", {"word": "err"}))
        ok(r_dyn_plain.get("ok") is False and connectors.is_tainted() is False,
           "a plain failure without outside text does NOT start taint")

        # 9e. Phone taint route POST /phone/v1/settings/connectors/taint (512-byte cap, app token only, never clears)
        orig_taint_now = taint.NOW
        taint.NOW = lambda: FAKE_NOW[0]
        try:
            import rivia_connectors_app as connectors_app

            taint.clear()
            t_route_0 = FAKE_NOW[0]
            # Admin token and missing token refused
            ok(http(BASE, "/phone/v1/settings/connectors/taint", ADMIN_TOK, {"source": "notification"})[0] == 403,
               "taint route refuses admin token with 403")
            ok(http(BASE, "/phone/v1/settings/connectors/taint", None, {"source": "notification"})[0] == 401,
               "taint route refuses missing token with 401")
            ok(taint.is_tainted() is False, "refused requests did not start taint")

            # Non-app_button door refused on handle_taint
            st_door, r_door = connectors_app.handle_taint({"source": "notification"}, door="rivia")
            ok(st_door == 403 and r_door.get("code") == "not_allowed" and taint.is_tainted() is False,
               "handle_taint refuses non-app_button door with 403 not_allowed")

            # Bad sources and extra keys return 400 without starting taint
            for bad_body in (
                {},
                {"source": ""},
                {"source": "   "},
                {"source": "a"},
                {"source": "Notification"},
                {"source": "bad source!"},
                {"source": "bad/source"},
                {"source": "x" * 33},
                {"source": 123},
                {"source": True},
                {"source": "notification", "clear": True},
                {"source": "email"},
                {"source": "foo"},
                {"source": "calendar_invite"},
            ):
                st_b, r_b = http(BASE, "/phone/v1/settings/connectors/taint", APP_TOK, bad_body)
                ok(st_b == 400 and r_b.get("ok") is False and taint.is_tainted() is False,
                   "taint route rejects bad body %r with 400: %s" % (bad_body, r_b))

            # Body over 512 bytes returns 413 too_big
            big_taint = b'{"source":"notification"}' + (b" " * 490)
            ok(len(big_taint) > 512, "over-limit taint probe is >512 bytes (%d)" % len(big_taint))
            st_tb, r_tb = http(BASE, "/phone/v1/settings/connectors/taint", APP_TOK, raw=big_taint)
            ok(st_tb == 413 and r_tb.get("code") == "too_big" and taint.is_tainted() is False,
               "taint route enforces 512-byte body cap: %s %s" % (st_tb, r_tb))

            # Non-POST methods refused with 405
            ok(http(BASE, "/phone/v1/settings/connectors/taint", APP_TOK, method="GET")[0] == 405
               and http(BASE, "/phone/v1/settings/connectors/taint", APP_TOK, method="DELETE")[0] == 405,
               "taint route refuses GET and DELETE with 405")

            # Valid POST starts taint for notification
            st_ok_t, r_ok_t = http(BASE, "/phone/v1/settings/connectors/taint", APP_TOK, {"source": "notification"})
            info_t = taint.since()
            ok(st_ok_t == 200 and r_ok_t.get("ok") is True and r_ok_t.get("tainted") is True
               and r_ok_t.get("source") == "notification"
               and taint.is_tainted() is True
               and info_t is not None and info_t["source"] == "notification",
               "POST /phone/v1/settings/connectors/taint starts taint for notification: %s" % r_ok_t)

            # While tainted from phone route, mode-2 hello_mark goes to Confirm and locked hello_mark stays locked
            m_notif_cf = asyncio.run(call_rivia("hello_mark", {"note": "from-notif"}))
            ok(m_notif_cf.get("ok") is True and m_notif_cf.get("status") == "needs_confirm",
               "phone taint route forces mode-2 connector acting tool to Confirm")
            http(BASE, "/phone/v1/settings/connectors/confirm", APP_TOK, {"id": m_notif_cf["confirm_id"], "decision": "decline"})

            connector_settings.set_unlocked("hello", "hello_mark", False, door="app_button", note="phone-taint-lock")
            ok(asyncio.run(call_rivia("hello_mark", {"note": "lk"})) == {"ok": False, "code": "locked"},
               "locked connector acting tool stays locked while tainted from phone route")
            connector_settings.set_unlocked("hello", "hello_mark", True, door="app_button", note="phone-taint-unlock")

            # Fake clock advance 600 s clears phone-started taint
            FAKE_NOW[0] = t_route_0 + 600.0
            ok(taint.is_tainted() is False, "phone-started taint expires after 10 minutes on fake clock")

            # The other allowed source, outside_text, also starts taint
            st_ot, r_ot = http(BASE, "/phone/v1/settings/connectors/taint", APP_TOK, {"source": "outside_text"})
            ok(st_ot == 200 and r_ot.get("ok") is True and r_ot.get("source") == "outside_text"
               and taint.is_tainted() is True and (taint.since() or {}).get("source") == "outside_text",
               "POST /phone/v1/settings/connectors/taint accepts outside_text: %s" % r_ot)
            taint.clear()

            # 9f. Phone notification note route POST /phone/v1/turn/notifications_note + taint.notified_within + sentinel
            import rivia_memory as _mem
            taint.clear()
            t_nn_0 = FAKE_NOW[0]

            # Admin token, missing token, non-app_button door, wrong HTTP methods refused
            ok(http(BASE, "/phone/v1/turn/notifications_note", ADMIN_TOK, {"count": 1, "apps": ["Messages"]})[0] == 403,
               "notifications_note refuses admin token with 403")
            ok(http(BASE, "/phone/v1/turn/notifications_note", None, {"count": 1, "apps": ["Messages"]})[0] == 401,
               "notifications_note refuses missing token with 401")
            st_nd, r_nd = connectors_app.handle_notifications_note({"count": 1, "apps": ["Messages"]}, door="rivia")
            ok(st_nd == 403 and r_nd.get("code") == "not_allowed" and taint.is_tainted() is False,
               "handle_notifications_note refuses non-app_button door with 403")
            ok(http(BASE, "/phone/v1/turn/notifications_note", APP_TOK, method="GET")[0] == 405
               and http(BASE, "/phone/v1/turn/notifications_note", APP_TOK, method="DELETE")[0] == 405,
               "notifications_note refuses GET and DELETE with 405")

            # Bad count, bad labels, 9 labels, bad at, extra keys -> 400 (no taint, no row)
            for bad_nn in (
                {},
                {"count": 1},
                {"apps": ["Messages"]},
                {"count": -1, "apps": ["Messages"]},
                {"count": 201, "apps": ["Messages"]},
                {"count": 1.5, "apps": ["Messages"]},
                {"count": "3", "apps": ["Messages"]},
                {"count": True, "apps": ["Messages"]},
                {"count": 1, "apps": "Messages"},
                {"count": 1, "apps": [""]},
                {"count": 1, "apps": ["   "]},
                {"count": 1, "apps": ["A" * 41]},
                {"count": 1, "apps": ["Messages: secret"]},
                {"count": 1, "apps": ["Messages\nInject"]},
                {"count": 1, "apps": ["Messages/Path"]},
                {"count": 1, "apps": [123]},
                {"count": 9, "apps": ["App %d" % i for i in range(9)]},
                {"count": 1, "apps": ["Messages"], "at": "now"},
                {"count": 1, "apps": ["Messages"], "at": True},
                {"count": 1, "apps": ["Messages"], "at": -5},
                {"count": 1, "apps": ["Messages"], "at": None},
                {"count": 1, "apps": ["Messages"], "sender": "Mom"},
            ):
                st_bn, r_bn = http(BASE, "/phone/v1/turn/notifications_note", APP_TOK, bad_nn)
                ok(st_bn == 400 and r_bn.get("ok") is False and taint.is_tainted() is False
                   and taint.notified_within() is False,
                   "notifications_note rejects bad body %r with 400 (no taint): %s" % (bad_nn, r_bn))

            # Body over 512 bytes -> 413 too_big
            big_nn = b'{"count":1,"apps":["Messages"]}' + (b" " * 490)
            ok(len(big_nn) > 512, "over-limit notifications_note probe is >512 bytes (%d)" % len(big_nn))
            st_bign, r_bign = http(BASE, "/phone/v1/turn/notifications_note", APP_TOK, raw=big_nn)
            ok(st_bign == 413 and r_bign.get("code") == "too_big" and taint.is_tainted() is False,
               "notifications_note enforces 512-byte cap with 413 too_big: %s %s" % (st_bign, r_bign))

            # Enable Layer 9 day log, test valid notifications_note write + taint
            toggles.set_switch("l9", True, door="app_button", note="notifications_note test")

            def _notif_tool_rows():
                c_t = _mem.today_open()
                try:
                    return [(r[0], json.loads(r[1] or "{}")) for r in c_t.execute(
                        "select text, meta from events where kind = 'tool' order by id"
                    ).fetchall() if json.loads(r[1] or "{}").get("connector") == "notifications"]
                finally:
                    c_t.close()

            n_before_nn = len(_notif_tool_rows())
            st_nn1, r_nn1 = http(BASE, "/phone/v1/turn/notifications_note", APP_TOK, {
                "count": 3,
                "apps": ["Messages", "Navy Federal"],
                "at": int(t_nn_0 * 1000),
            })
            nn_rows = _notif_tool_rows()
            ok(st_nn1 == 200 and r_nn1 == {"ok": True, "tainted": True, "logged": True}
               and taint.is_tainted() is True and taint.notified_within() is True
               and len(nn_rows) == n_before_nn + 1
               and nn_rows[-1][0] == "checked your notifications: 3 from Messages, Navy Federal"
               and nn_rows[-1][1] == {
                   "connector": "notifications",
                   "tool": "recent_notifications",
                   "remember": "note",
                   "untrusted": True,
                   "note_only": True,
               },
               "notifications_note starts taint and writes one note-only tool row: %s / %s"
               % (r_nn1, nn_rows[-1] if nn_rows else None))

            # Punctuation allowed in app labels (. & ' -) and count=0 with empty apps list
            st_nn2, r_nn2 = http(BASE, "/phone/v1/turn/notifications_note", APP_TOK, {
                "count": 4,
                "apps": ["U.S. Bank", "AT&T", "O'Reilly", "T-Mobile"],
                "at": int(t_nn_0 * 1000),
            })
            st_nn3, r_nn3 = http(BASE, "/phone/v1/turn/notifications_note", APP_TOK, {
                "count": 0,
                "apps": [],
                "at": int(t_nn_0 * 1000),
            })
            nn_rows = _notif_tool_rows()
            ok(st_nn2 == 200 and r_nn2["logged"] is True
               and nn_rows[-2][0] == "checked your notifications: 4 from U.S. Bank, AT&T, O'Reilly, T-Mobile"
               and st_nn3 == 200 and r_nn3["logged"] is True
               and nn_rows[-1][0] == "checked your notifications: 0",
               "notifications_note allows . & ' - in labels and formats count=0 / empty apps cleanly")

            # Later email mark does NOT clear notified_within; expires 10 min after notification mark
            FAKE_NOW[0] = t_nn_0 + 60.0
            taint.mark("email")
            ok(taint.notified_within() is True and (taint.since() or {}).get("source") == "email",
               "notified_within stays True after later email mark in the same window")
            FAKE_NOW[0] = t_nn_0 + 600.0
            ok(taint.notified_within() is False and taint.is_tainted() is True,
               "notified_within expires 10 min after notification mark even while later email taint stays active")

            # Day logging OFF -> logged=False, NO new row, but taint STILL starts!
            taint.clear()
            toggles.set_switch("l9", False, door="app_button", note="notifications_note logging off test")
            n_off_before = len(_notif_tool_rows())
            st_off, r_off = http(BASE, "/phone/v1/turn/notifications_note", APP_TOK, {
                "count": 2,
                "apps": ["Messages"],
                "at": int(FAKE_NOW[0] * 1000),
            })
            ok(st_off == 200 and r_off == {"ok": True, "tainted": True, "logged": False}
               and taint.is_tainted() is True and taint.notified_within() is True
               and len(_notif_tool_rows()) == n_off_before,
               "notifications_note with logging off answers logged=False but still starts taint: %s" % r_off)

            # SENTINEL smuggling test: try to smuggle ZZ-SENTINEL-4471 in extra key on notifications_note (400)
            # AND in reply text with after_notifications=True (200 note_only); verify zero occurrences on disk (bytes)
            toggles.set_switch("l9", True, door="app_button", note="notifications sentinel test")
            taint.clear()
            SENTINEL_NN = "ZZ-SENTINEL-4471"
            st_smug, r_smug = http(BASE, "/phone/v1/turn/notifications_note", APP_TOK, {
                "count": 2,
                "apps": ["Messages"],
                "at": int(FAKE_NOW[0] * 1000),
                "body": SENTINEL_NN,
            })
            ok(st_smug == 400 and r_smug.get("ok") is False and taint.is_tainted() is False,
               "notifications_note smuggling extra key with sentinel returns 400 and starts no taint")
            st_rep_s, r_rep_s = http(BASE, "/phone/v1/turn/reply", APP_TOK, {
                "message_id": "ap-sentinel-1",
                "text": "Here are your texts and alerts including " + SENTINEL_NN + " right from your phone.",
                "at": int(FAKE_NOW[0] * 1000),
                "tool_only": False,
                "after_notifications": True,
            })
            ok(st_rep_s == 200 and r_rep_s.get("note_only") is True,
               "reply with sentinel and after_notifications=True answers 200 note_only=True")
            scanned_nn, leaks_nn = [], []
            for _root, _, _files in os.walk(RIVIA_DIR):
                for _fn in sorted(_files):
                    _fp = os.path.join(_root, _fn)
                    scanned_nn.append(_fn)
                    if SENTINEL_NN.encode("utf-8") in open(_fp, "rb").read():
                        leaks_nn.append(_fp)
            ok("body.db" in scanned_nn and "today.db" in scanned_nn and not leaks_nn,
               "SENTINEL %s appears in zero files in RIVIA_DIR (%d files scanned, leaks=%s)"
               % (SENTINEL_NN, len(scanned_nn), leaks_nn))
            toggles.set_switch("l9", False, door="app_button", note="notifications_note test cleanup")
            taint.clear()
        finally:
            taint.NOW = orig_taint_now
    finally:
        connectors._TOOL_RUNNERS["with_tests_echo"]["untrusted_output"] = orig_wt_untrusted
        connectors._TOOL_RUNNERS["with_tests_echo"]["fn"] = orig_wt_fn
        connectors.clear_taint()
        toggles.set_switch("connector.with_tests", False, door="app_button", note="taint test cleanup")
        bcon_t = normal.db_open()
        try:
            bcon_t.execute("delete from skill_modes where skill = 'tool:hello_mark'")
        finally:
            bcon_t.close()

finally:
    server.should_exit = True
    tok_srv.shutdown()

print("\n%d checks, %d failed" % (CHECKS, FAILED))
sys.exit(1 if FAILED else 0)
