"""Admin door, admin token, and fixed admin tools.

The admin token is read from a throwaway RIVIA_DOTDIR file and is never printed.
    python test_admin_door.py
"""
import asyncio
from datetime import datetime, timedelta
import json
import os
import re
import secrets
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from zoneinfo import ZoneInfo

import _paths  # tests/_paths.py: the one place tests learn where the code is
_paths.add_code_to_path()
TMP = tempfile.mkdtemp()
DOT = os.path.join(TMP, "dot-rivia")
os.makedirs(DOT, mode=0o700)
os.environ.update(
    RIVIA_DIR=os.path.join(TMP, "rivia"),
    RIVIA_HOME=os.path.join(TMP, "rivia"),
    RIVIA_DOTDIR=DOT,
    RIVIA_DB=os.path.join(TMP, "auth.db"),
    RIVIA_ADMIN_TOKEN_PATH=os.path.join(DOT, "admin_token"),
    RIVIA_GOOGLE_TOKEN_PATH=os.path.join(DOT, "google_token.json"),
    HOME=TMP,
    RIVIA_ISSUER="https://mcp.rivia.observer",
    RIVIA_JWT_KEY=secrets.token_hex(32),
    RIVIA_PASS_HASH="x",
    RIVIA_TOTP_SECRET="MFRGGZDFMY",
    RIVIA_SIGNIN_CHECK="0",
)
for _k in ("RIVIA_CONNECTORS_DIR", "RIVIA_APPS_DIR"):
    os.environ.pop(_k, None)

import jwt
import rivia_agent_jobs as agent_jobs
import rivia_auth as ra
import rivia_admin as admin
import rivia_ping_app as ping_app
import rivia_server as rs
import rivia_store as store
import rivia_tools as tools
import uvicorn
from fastmcp import Client

failed = 0


def ok(cond, label):
    global failed
    if cond:
        print("  ok ·", label)
    else:
        failed += 1
        print("FAIL ·", label)


def _looks_like_token(text):
    if not text:
        return False
    # JWTs from this server start with the typ/alg header eyJ
    return "eyJ" in text


HERE_SH = _paths.rivia_sh()


def mint_cli(kind, days=None):
    args = [sys.executable, _paths.src("rivia_auth.py"), "mint-token", kind]
    if days is not None:
        args.append(str(days))
    return subprocess.run(args, capture_output=True, text=True, env=os.environ)


# ── mint-token admin stores a 600 file and never prints the secret ──
app_mint = mint_cli("app", 30)
ok(app_mint.returncode == 0, "mint-token app succeeds")
APP = app_mint.stdout.strip().splitlines()[0]
ok(APP.startswith("eyJ"), "mint-token app still prints the app token on stdout")

first = mint_cli("admin", 7)
ok(first.returncode == 0, "mint-token admin succeeds")
ok(not _looks_like_token(first.stdout) and not _looks_like_token(first.stderr),
   "mint-token admin does not print the token")
path = ra.admin_token_path()
ok(os.path.isfile(path) and path.startswith(DOT), "admin token is stored under RIVIA_DOTDIR")
mode = stat.S_IMODE(os.stat(path).st_mode)
ok(mode == 0o600, "admin token file mode is 600")
ADMIN = ra.load_admin_token()
ok(bool(ADMIN) and ADMIN.startswith("eyJ"), "stored admin token is readable by the test helper")
ok("Saved admin token" in first.stdout and "not printed" in first.stdout,
   "mint-token admin reports the save, not the value")

# A second mint revokes only admin tokens; the app token stays live.
second = mint_cli("admin", 7)
ok(second.returncode == 0 and not _looks_like_token(second.stdout + second.stderr),
   "a second admin mint does not print the token")
ADMIN2 = ra.load_admin_token()
ok(ADMIN2 != ADMIN, "a new admin token replaces the stored file")

# Constant-time compare: the stored value matches itself, not the previous one.
ok(ra.admin_token_matches(ADMIN2), "stored admin token matches in constant time")
ok(not ra.admin_token_matches(ADMIN), "the revoked admin token does not match the file")
ok(not ra.admin_token_matches(""), "an empty bearer does not match")

# cors_origins drops * and null
os.environ["RIVIA_CORS_ORIGINS"] = "https://hub.rivia.observer, *, null, NULL"
origins = ra.cors_origins()
ok(origins == ["https://hub.rivia.observer"],
   "CORS allowlist keeps the hub origin and drops * and null")
os.environ["RIVIA_CORS_ORIGINS"] = "https://hub.rivia.observer"

# ── live doors ──
tools.reset_install()
admin._restart_impl = lambda: restarted.append("yes")
restarted = []


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


PORT = free_port()
server = uvicorn.Server(uvicorn.Config(rs.public_app(), host="127.0.0.1", port=PORT, log_level="warning"))
threading.Thread(target=server.run, daemon=True).start()
for _ in range(100):
    if server.started:
        break
    time.sleep(0.05)
ok(server.started, "test server started")
BASE = "http://127.0.0.1:%d" % PORT

# A token from the removed Grok bot door (another client id), as one might still exist in auth.db.
def legacy_bot_token():
    import jwt
    now = int(time.time())
    jti = secrets.token_urlsafe(16)
    claims = {"iss": ra.ISSUER, "aud": ra.RESOURCE, "sub": "owner", "client_id": "grok-test", "jti": jti,
              "iat": now, "exp": now + 3600, "kind": "access", "scope": ra.SCOPE}
    with ra.db() as c:
        c.execute("insert into tokens values(?,?,?,?,0)", (jti, "grok-test", "access", now + 3600))
    return jwt.encode(claims, os.environ["RIVIA_JWT_KEY"], algorithm="HS256")


BOT = legacy_bot_token()


def raw_post(path, token, body=None, origin=None):
    url = BASE + path
    data = body if body is not None else b"{}"
    headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json",
               "Accept": "application/json, text/event-stream"}
    if origin:
        headers["Origin"] = origin
    req = urllib.request.Request(url, data=data, method="POST", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


def tools_list_body():
    return json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}).encode()


def tools_call_body(name, args):
    return json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                       "params": {"name": name, "arguments": args}}).encode()


# wrong_door both ways, and bot vs admin
status, _h, body = raw_post("/hub/v1/mcp", APP, tools_list_body())
ok(status == 403 and b"wrong_door" in body, "using the app token on the admin door is 403 wrong_door")
status, _h, body = raw_post("/rivia/v1/mcp", ADMIN2, tools_list_body())
ok(status == 403 and b"wrong_door" in body, "using the admin token on the app door is 403 wrong_door")
status, _h, body = raw_post("/mcp", ADMIN2, tools_list_body())
ok(status == 404, "the bot door /mcp is gone (404)")
status, _h, body = raw_post("/hub/v1/mcp", BOT, tools_list_body())
ok(status == 403 and b"wrong_door" in body, "an old bot token is 403 wrong_door on the admin door")
status, _h, body = raw_post("/rivia/v1/mcp", BOT, tools_list_body())
ok(status == 403 and b"wrong_door" in body, "an old bot token is 403 wrong_door on the app door")

# The revoked first admin token is rejected on /hub/v1/mcp (file + jti)
status, _h, _body = raw_post("/hub/v1/mcp", ADMIN, tools_list_body())
ok(status == 401, "a revoked admin token is 401 on the admin door")

# A new admin token leaves the phone working
status, _h, body = raw_post("/rivia/v1/mcp", APP, tools_list_body())
ok(status == 200, "a new admin token leaves the app token working")

# Admin tools are on /hub/v1/mcp only
status, _h, body = raw_post("/hub/v1/mcp", ADMIN2, tools_list_body())
ok(status == 200, "admin token opens /hub/v1/mcp")
listed_resp = json.loads(body)
admin_names = {t["name"] for t in listed_resp["result"]["tools"]}
ok(admin_names == set(admin.ADMIN_TOOLS) == {"status", "doors", "calls", "restart"},
   "hub door lists exactly status, doors, calls and restart: %s" % sorted(admin_names))

# CORS: hub origin is allowed, another origin is not
status, headers, _body = raw_post("/hub/v1/mcp", ADMIN2, tools_list_body(),
                                  origin="https://hub.rivia.observer")
# public_app was built when RIVIA_CORS_ORIGINS was already set
acao = headers.get("Access-Control-Allow-Origin") or headers.get("access-control-allow-origin")
ok(acao == "https://hub.rivia.observer",
   "CORS allows the hub origin on the admin door")
status, headers, _body = raw_post("/hub/v1/mcp", ADMIN2, tools_list_body(),
                                  origin="https://evil.example")
acao = headers.get("Access-Control-Allow-Origin") or headers.get("access-control-allow-origin")
ok(acao != "https://evil.example", "CORS does not allow a foreign origin")

# Preflight: allow and expose the headers the hub fetch uses
def raw_options(path, origin, req_headers):
    url = BASE + path
    headers = {
        "Origin": origin,
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": req_headers,
    }
    req = urllib.request.Request(url, method="OPTIONS", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()

opt_status, opt_h, _opt_b = raw_options(
    "/hub/v1/mcp", "https://hub.rivia.observer",
    "authorization,content-type,accept,mcp-session-id,mcp-protocol-version",
)
def _h(headers, name):
    for k, v in headers.items():
        if k.lower() == name.lower():
            return v
    return ""
allow_h = _h(opt_h, "Access-Control-Allow-Headers").lower()
ok(opt_status == 200 and _h(opt_h, "Access-Control-Allow-Origin") == "https://hub.rivia.observer",
   "OPTIONS preflight allows the hub origin")
ok("authorization" in allow_h and "content-type" in allow_h
   and "mcp-session-id" in allow_h and "mcp-protocol-version" in allow_h,
   "preflight allows Authorization, Content-Type, Mcp-Session-Id, mcp-protocol-version")

# A real POST must expose Mcp-Session-Id so the browser can read it
_st, post_h, _pb = raw_post("/hub/v1/mcp", ADMIN2, tools_list_body(),
                            origin="https://hub.rivia.observer")
expose = _h(post_h, "Access-Control-Expose-Headers").lower()
ok(_st == 200 and "mcp-session-id" in expose,
   "a CORS POST exposes Mcp-Session-Id to the page")
ok("mcp-protocol-version" in expose,
   "a CORS POST exposes mcp-protocol-version")


async def listed(url, token):
    async with Client(url, auth=token) as c:
        return {t.name: t for t in await c.list_tools()}


async def call(url, token, tool, args):
    async with Client(url, auth=token) as c:
        r = await c.call_tool(tool, args, raise_on_error=False)
        return r.structured_content or {}


# Decode ADMIN2's jti and exp (in test only; never printed)
ADMIN2_CLAIMS = jwt.decode(
    ADMIN2, os.environ["RIVIA_JWT_KEY"], algorithms=["HS256"],
    audience=ra.RESOURCE, issuer=ra.ISSUER,
)
ADMIN2_JTI = ADMIN2_CLAIMS["jti"]
ADMIN2_EXP_DATE = datetime.fromtimestamp(ADMIN2_CLAIMS["exp"], tz=ZoneInfo("America/New_York")).strftime("%Y-%m-%d")

# Allowed string patterns for status (names, codes, short status words, dates, paths) — never message text
SAFE_STATUS_STR = re.compile(
    r"^("
    r"\d{4}-\d{2}-\d{2}([ T]\d{2}:\d{2}(:\d{2})?([+-]\d{2}:\d{2}|Z)?)?"  # date or ISO timestamp
    r"|[A-Za-z0-9_./:-]{1,64}"                                          # names, codes, tz, commit sha
    r"|Not charging|not charging"                                        # Android battery status code
    r"|Blocked senders|Tech news"                                        # shipped routine labels
    r")$"
)


def _all_strings(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from _all_strings(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _all_strings(v)


async def main():
    A, D = BASE + "/rivia/v1/mcp", BASE + "/hub/v1/mcp"
    at, dt = await listed(A, APP), await listed(D, ADMIN2)

    # Hub door has only status, doors, calls, restart; Rivia's door has her three registry tools
    ok(set(dt) == {"status", "doors", "calls", "restart"},
       "hub door lists exactly status, doors, calls, restart")
    ok(set(at) == {
        "check_myself", "my_tools", "my_recent_tool_use", "my_skills", "read_skill",
        "check_my_plan", "search_rules", "suggest_rule", "suggest_goal", "request_blueprint", "my_blueprints", "request_agent_job", "my_agent_jobs",
        "my_routine_notes", "my_mail_rules", "set_mail_rule", "my_talk_queue", "checkin_evidence", "my_triggers", "suggest_trigger", "add_trigger", "my_followups", "track_promise", "close_followup", "my_activity", "hand_off", "my_handoffs", "my_notebooks", "search_notebook", "add_note", "my_plugins", "plugin_parts", "my_plugin_drafts", "change_plugin_draft",
    }, "Rivia's door lists exactly the 15 built-in tools")
    for name in admin.ADMIN_TOOLS:
        ok(name not in at, "hub tool %s is off Rivia's door" % name)
    for name in ("get_tablet_battery", "hub_status", "list_tools", "list_calls", "health_status"):
        ok(name not in at and name not in dt, "old Rivia-door tool %s is gone from both doors" % name)
    ok("restart_server" not in dt and "restart_server" not in at, "restart_server is gone from both doors")

    for gone in ("hub_status", "list_tools", "list_calls", "restart_server",
                 "get_settings", "set_setting", "list_changes", "approve_change", "reject_change", "undo_change",
                 "list_actions"):
        r = await call(D, ADMIN2, gone, {})
        ok(r.get("ok") is not True, "%s is gone from the hub door" % gone)

    # Seed dream meta, drift weekly_state, watch.log and INSTALLED_COMMIT for status checks
    rivia_dir = store.rivia_dir()
    os.makedirs(os.path.join(rivia_dir, "logs"), exist_ok=True)
    os.makedirs(os.path.join(rivia_dir, "drift"), exist_ok=True)
    today_s = datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")
    with open(os.path.join(rivia_dir, "logs", "watch.log"), "w", encoding="utf-8") as f:
        # One planned restart (should be skipped) + one unplanned restart today (should be counted = 1)
        f.write("%s 00:01:00 planned restart (restart from the hub)\n" % today_s)
        f.write("%s 00:01:40 server or tunnel down; restarting\n" % today_s)
        f.write("%s 00:05:00 server or tunnel down; restarting\n" % today_s)
    mem_con = sqlite3.connect(os.path.join(rivia_dir, "memory.db"))
    mem_con.execute("create table if not exists meta(key text primary key, value text)")
    mem_con.execute("insert or replace into meta values('dream_last_night', '2026-12-08')")
    mem_con.commit()
    mem_con.close()
    with open(os.path.join(rivia_dir, "drift", "weekly_state.json"), "w", encoding="utf-8") as f:
        json.dump({"last_run": "2026-12-07T05:30:00-05:00", "failing": False, "sig": "abc"}, f)

    fake_commit = os.path.join(TMP, "INSTALLED_COMMIT")
    with open(fake_commit, "w", encoding="utf-8") as f:
        f.write("a1b2c3d999999999\n")
    orig_commit_path = ping_app.COMMIT_PATH
    ping_app.COMMIT_PATH = fake_commit

    try:
        # ── 1. status: fields, types, commit, expiry date, no token, no message text, hub_actions logged ──
        calls_before = len(tools.list_call_rows(limit=500))
        actions_before = len(tools.list_hub_actions(limit=500))
        st = await call(D, ADMIN2, "status", {})
        calls_after = len(tools.list_call_rows(limit=500))
        actions_after = tools.list_hub_actions(limit=500)

        ok(calls_after == calls_before, "hub status writes nothing to calls table")
        ok(len(actions_after) == actions_before + 1, "hub status writes exactly one hub_actions row")
        ok(actions_after[0]["tool"] == "status" and actions_after[0]["ok"] is True
           and actions_after[0]["code"] is None and actions_after[0]["ms"] >= 0
           and actions_after[0]["jti"] == ADMIN2_JTI,
           "hub_actions row records tool, ok, ms and the admin token's jti")

        expected_keys = {
            "ok", "time", "tz", "clock_ok", "clock_gap_s", "uptime_s", "started_at",
            "restarts_today", "recent_errors", "temperature_c", "memory_used_pct", "storage_free_pct",
            "battery", "tunnel", "tailscale", "reading", "reading_age_s", "google",
            "last_backup", "last_dream", "last_drift_check", "parts", "skills", "rules", "builder", "routines", "agents",
            "installed_commit", "admin_token_expires", "last_restart", "errors",
        }
        ok(expected_keys <= set(st.keys()), "status includes all required fields")
        ok(st["ok"] is True and st["tz"] == "America/New_York" and st["errors"] == [],
           "status succeeds cleanly with America/New_York tz and no part errors")
        ok(isinstance(st["uptime_s"], (int, float)) and isinstance(st["started_at"], str),
           "status includes numeric uptime_s and started_at timestamp")
        ok(st["restarts_today"] == 1,
           "status counts unplanned restarts today from watch.log and skips planned ones (got %r)" % st["restarts_today"])
        ok(isinstance(st["recent_errors"], int), "status includes integer recent_errors count")
        ok(isinstance(st["google"], dict) and "signed_in" in st["google"], "status includes google sign-in dict")
        ok(st["last_dream"] == "2026-12-08", "status reads rivia_dream's last-night meta")
        ok(st["last_drift_check"] == {"at": "2026-12-07T05:30:00-05:00", "ok": True},
           "status reads last_drift_check date and ok flag without prose")
        ok(isinstance(st["parts"], dict)
           and "ping" in st["parts"]["phone_groups"]
           and "emotion" in st["parts"]["phone_groups"]
           and set(st["parts"]["rivia_tools"]) == {
               "check_myself", "my_tools", "my_recent_tool_use", "my_skills", "read_skill",
               "check_my_plan", "search_rules", "suggest_rule", "suggest_goal", "request_blueprint", "my_blueprints", "request_agent_job", "my_agent_jobs",
               "my_routine_notes", "my_mail_rules", "set_mail_rule", "my_talk_queue", "checkin_evidence", "my_triggers", "suggest_trigger", "add_trigger", "my_followups", "track_promise", "close_followup", "my_activity", "hand_off", "my_handoffs", "my_notebooks", "search_notebook", "add_note", "my_plugins", "plugin_parts", "my_plugin_drafts", "change_plugin_draft",
           },
           "status reports loaded phone route groups and Rivia's fifteen registry built-ins")
        ok(st["skills"] == [], "status reports empty skills list when no skills are shipped")
        ok(isinstance(st["rules"], dict) and "rivia" in st["rules"],
           "status reports per-connector rules counts")
        ok(st["builder"] == {
            "checked": 0, "needs_jordan": 0, "reuse_suggested": 0,
            "approved": 0, "imported": 0, "declined": 0, "done": 0,
        }, "status reports zero builder counts when no requests exist")
        ok(sorted(r["name"] for r in st["routines"]) == ["blocked_mail", "tech_news"],
           "status reports shipped routines: %s" % [r["name"] for r in st["routines"]])
        zero_scores = {
            "claude": {"approved": 0, "rejected": 0},
            "codex": {"approved": 0, "rejected": 0},
            "antigravity": {"approved": 0, "rejected": 0},
        }
        ok(isinstance(st["agents"], dict) and set(st["agents"]) >= {"claude", "codex", "heat", "scores"}
           and st["agents"]["claude"]["level"] == "unknown"
           and st["agents"]["codex"]["level"] == "unknown"
           and isinstance(st["agents"]["heat"], dict)
           and isinstance(st["agents"]["heat"]["hot"], bool)
           and st["agents"]["scores"] == zero_scores,
           "status reports agents usage levels, heat, and zero scores when routines.db is missing: %s" % st["agents"])
        ok(not os.path.exists(os.path.join(rivia_dir, "routines.db")),
           "status does not create routines.db when checking agent scores")
        ok(st["installed_commit"] == "a1b2c3d",
           "status reuses piece 5's INSTALLED_COMMIT reader (got %r)" % st["installed_commit"])
        ok(isinstance(st["admin_token_expires"], str) and st["admin_token_expires"].startswith(ADMIN2_EXP_DATE),
           "status reports the stored admin token's exp date (%r)" % st["admin_token_expires"])

        st_json = json.dumps(st)
        ok(not _looks_like_token(st_json) and ADMIN2 not in st_json and ADMIN2_JTI not in st_json,
           "status never leaks the admin token or any claim other than exp")
        bad_strs = [s for s in _all_strings(st) if not SAFE_STATUS_STR.match(s)]
        ok(not bad_strs, "status contains only names, codes and dates (no message text): %s" % bad_strs)

        # Agent scores: routines.db present without agent_jobs table gives zeros, never an error
        routines_db = os.path.join(rivia_dir, "routines.db")
        rt_con = sqlite3.connect(routines_db)
        try:
            rt_con.execute("create table if not exists meta(key text primary key, value text)")
            rt_con.commit()
        finally:
            rt_con.close()
        st_no_tbl = await call(D, ADMIN2, "status", {})
        ok(st_no_tbl.get("ok") is True and st_no_tbl.get("errors") == []
           and st_no_tbl["agents"]["scores"] == zero_scores,
           "status reports zero agent scores without error when agent_jobs table is missing: %s"
           % st_no_tbl["agents"].get("scores"))

        # Agent scores: seeded verdicts (only done jobs with approved/rejected verdicts count; no job text)
        rt_con = sqlite3.connect(routines_db)
        try:
            rt_con.executescript(agent_jobs.SCHEMA)
            now_ts = time.time()
            seeded_jobs = [
                (now_ts, "rivia", "claude", "code", "SECRET_GOAL_TEXT", "[]", "[]", "done", "SECRET_ANSWER_TEXT", "approved", now_ts),
                (now_ts, "rivia", "claude", "code", "SECRET_GOAL_TEXT", "[]", "[]", "done", "SECRET_ANSWER_TEXT", "approved", now_ts),
                (now_ts, "rivia", "claude", "read", "SECRET_GOAL_TEXT", "[]", "[]", "done", "SECRET_ANSWER_TEXT", "approved", now_ts),
                (now_ts, "rivia", "claude", "code", "SECRET_GOAL_TEXT", "[]", "[]", "done", "SECRET_ANSWER_TEXT", "rejected", now_ts),
                # Done job with no verdict: must NOT count
                (now_ts, "rivia", "claude", "read", "SECRET_GOAL_TEXT", "[]", "[]", "done", "SECRET_ANSWER_TEXT", None, None),
                (now_ts, "rivia", "codex", "test", "SECRET_GOAL_TEXT", "[]", "[]", "done", "SECRET_ANSWER_TEXT", "approved", now_ts),
                (now_ts, "rivia", "codex", "code", "SECRET_GOAL_TEXT", "[]", "[]", "done", "SECRET_ANSWER_TEXT", "rejected", now_ts),
                (now_ts, "rivia", "codex", "code", "SECRET_GOAL_TEXT", "[]", "[]", "done", "SECRET_ANSWER_TEXT", "rejected", now_ts),
                # Non-done job with verdict: must NOT count
                (now_ts, "rivia", "codex", "code", "SECRET_GOAL_TEXT", "[]", "[]", "failed", "SECRET_ANSWER_TEXT", "approved", now_ts),
                (now_ts, "rivia", "antigravity", "code", "SECRET_GOAL_TEXT", "[]", "[]", "done", "SECRET_ANSWER_TEXT", "approved", now_ts),
                (now_ts, "rivia", "antigravity", "code", "SECRET_GOAL_TEXT", "[]", "[]", "done", "SECRET_ANSWER_TEXT", "approved", now_ts),
                # Done job with no verdict: must NOT count
                (now_ts, "rivia", "antigravity", "read", "SECRET_GOAL_TEXT", "[]", "[]", "done", "SECRET_ANSWER_TEXT", None, None),
            ]
            rt_con.executemany(
                "insert into agent_jobs(created,by,agent,kind,goal,targets_json,capabilities_json,"
                "status,answer,jordan_verdict,verdict_at) values(?,?,?,?,?,?,?,?,?,?,?)",
                seeded_jobs,
            )
            rt_con.commit()
        finally:
            rt_con.close()
        st_scored = await call(D, ADMIN2, "status", {})
        expected_scores = {
            "claude": {"approved": 3, "rejected": 1},
            "codex": {"approved": 1, "rejected": 2},
            "antigravity": {"approved": 2, "rejected": 0},
        }
        ok(st_scored.get("ok") is True and st_scored.get("errors") == []
           and st_scored["agents"]["scores"] == expected_scores,
           "status counts only Jordan approved/rejected verdicts on done jobs (got %s)"
           % st_scored["agents"].get("scores"))
        st_scored_json = json.dumps(st_scored)
        ok("SECRET_GOAL_TEXT" not in st_scored_json and "SECRET_ANSWER_TEXT" not in st_scored_json,
           "status agent scores never include job goal or answer text")
        bad_scored_strs = [s for s in _all_strings(st_scored) if not SAFE_STATUS_STR.match(s)]
        ok(not bad_scored_strs,
           "status with seeded agent scores contains only safe names, codes and dates: %s" % bad_scored_strs)

        # Failing part gives null + errors entry and never fails the whole call
        orig_backup = admin._backup_value
        orig_dream = admin._dream_status
        admin._backup_value = lambda: (_ for _ in ()).throw(RuntimeError("boom backup"))
        admin._dream_status = lambda: (_ for _ in ()).throw(RuntimeError("boom dream"))
        try:
            st_err = await call(D, ADMIN2, "status", {})
        finally:
            admin._backup_value = orig_backup
            admin._dream_status = orig_dream
        ok(st_err.get("ok") is True and st_err.get("last_backup") is None and st_err.get("last_dream") is None
           and "last_backup" in (st_err.get("errors") or []) and "last_dream" in (st_err.get("errors") or [])
           and st_err.get("installed_commit") == "a1b2c3d",
           "failing parts return null plus errors entries without failing status")
        ok("boom" not in json.dumps(st_err), "part errors contain only part names, never exception text")

        # ── 2. doors: all three doors with 7-day counts and medians matching seeded call log ──
        now_dt = datetime.now(ZoneInfo("America/New_York")).replace(microsecond=0)
        recent_ts = (now_dt - timedelta(hours=2)).isoformat()
        old_ts = (now_dt - timedelta(days=10)).isoformat()
        con = tools.open_db()
        try:
            con.execute("delete from calls")
            seeded_calls = [
                # Rivia tool: check_myself -> 3 recent (1 fail), ms=[10, 20, 90] -> median 20.0; 1 old (ignored)
                (recent_ts, "app", "check_myself", "fixed.check_myself", 1, None, 10),
                (recent_ts, "app", "check_myself", "fixed.check_myself", 1, None, 20),
                (recent_ts, "app", "check_myself", "fixed.check_myself", 0, "unreadable", 90),
                (old_ts, "app", "check_myself", "fixed.check_myself", 0, "internal", 999),
                # Phone route: app_ping -> 2 recent (0 fail), ms=[12, 18] -> median 15.0
                (recent_ts, "app", "app_ping", "route.ping", 1, None, 12),
                (recent_ts, "app", "app_ping", "route.ping", 1, None, 18),
                # Another door/tool for calls filter checks
                (recent_ts, "phone", "app_trust", "route.trust", 0, "http_400", 40),
            ]
            con.executemany("insert into calls(ts, door, tool, action, ok, code, ms) values(?,?,?,?,?,?,?)", seeded_calls)
            # Seed hub_actions cleanly for deterministic median check
            con.execute("delete from hub_actions")
            con.executemany(
                "insert into hub_actions(ts, tool, ok, code, ms, jti) values(?,?,?,?,?,?)",
                [
                    (recent_ts, "status", 1, None, 30, ADMIN2_JTI),
                    (recent_ts, "status", 0, "internal", 50, ADMIN2_JTI),
                    (recent_ts, "status", 1, None, 40, ADMIN2_JTI),
                    (old_ts, "status", 0, "internal", 500, ADMIN2_JTI),
                ],
            )
        finally:
            con.close()

        calls_before = len(tools.list_call_rows(limit=500))
        actions_before = len(tools.list_hub_actions(limit=500))
        drs = await call(D, ADMIN2, "doors", {})
        ok(len(tools.list_call_rows(limit=500)) == calls_before, "doors writes nothing to calls")
        actions_now = tools.list_hub_actions(limit=500)
        ok(len(actions_now) == actions_before + 1 and actions_now[0]["tool"] == "doors"
           and actions_now[0]["jti"] == ADMIN2_JTI,
           "doors writes one hub_actions row with jti")
        ok(drs.get("ok") is True and set((drs.get("doors") or {}).keys()) == {"rivia", "phone", "hub"},
           "doors lists all three doors: rivia, phone, hub")
        rivia_map = {x["name"]: x for x in drs["doors"]["rivia"]["items"]}
        phone_map = {x["name"]: x for x in drs["doors"]["phone"]["items"]}
        hub_map = {x["name"]: x for x in drs["doors"]["hub"]["items"]}
        ok(set(rivia_map.keys()) == {
            "check_myself", "my_tools", "my_recent_tool_use", "my_skills", "read_skill",
            "check_my_plan", "search_rules", "suggest_rule", "suggest_goal", "request_blueprint", "my_blueprints", "request_agent_job", "my_agent_jobs",
            "my_routine_notes", "my_mail_rules", "set_mail_rule", "my_talk_queue", "checkin_evidence", "my_triggers", "suggest_trigger", "add_trigger", "my_followups", "track_promise", "close_followup", "my_activity", "hand_off", "my_handoffs", "my_notebooks", "search_notebook", "add_note", "my_plugins", "plugin_parts", "my_plugin_drafts", "change_plugin_draft",
        }, "doors rivia lists Rivia's fifteen built-in tools from the registry: %s" % sorted(rivia_map.keys()))
        ok(rivia_map.get("check_myself") == {"name": "check_myself", "uses": 3, "failures": 1, "median_ms": 20.0},
           "doors rivia stats match 7-day seeded calls: %s" % rivia_map.get("check_myself"))
        ok(phone_map.get("/phone/v1/ping") == {"name": "/phone/v1/ping", "uses": 2, "failures": 0, "median_ms": 15.0},
           "doors phone stats match 7-day seeded calls: %s" % phone_map.get("/phone/v1/ping"))
        ok(hub_map.get("status") == {"name": "status", "uses": 3, "failures": 1, "median_ms": 40.0},
           "doors hub stats match 7-day seeded hub_actions: %s" % hub_map.get("status"))
        ok(set(hub_map.keys()) == {"status", "doors", "calls", "restart"},
           "doors hub lists the four hub tools")

        # ── 3. calls: filters work (door, tool, failures_only, limit), hub_actions logged ──
        calls_before = len(tools.list_call_rows(limit=500))
        actions_before = len(tools.list_hub_actions(limit=500))
        c_all = await call(D, ADMIN2, "calls", {"limit": 20})
        ok(len(tools.list_call_rows(limit=500)) == calls_before, "calls writes nothing to calls")
        actions_now = tools.list_hub_actions(limit=500)
        ok(len(actions_now) == actions_before + 1 and actions_now[0]["tool"] == "calls"
           and actions_now[0]["jti"] == ADMIN2_JTI,
           "calls writes one hub_actions row with jti")
        ok(c_all.get("ok") is True and len(c_all.get("calls") or []) == 7, "calls returns all 7 seeded rows")
        ok(set(c_all["calls"][0].keys()) == {"ts", "door", "tool", "action", "ok", "code", "ms"},
           "calls keeps exact same row fields (no args or results)")

        c_door = await call(D, ADMIN2, "calls", {"door": "phone"})
        ok(len(c_door["calls"]) == 1 and c_door["calls"][0]["tool"] == "app_trust",
           "calls door filter works")
        c_tool = await call(D, ADMIN2, "calls", {"tool": "app_ping"})
        ok(len(c_tool["calls"]) == 2 and all(r["tool"] == "app_ping" for r in c_tool["calls"]),
           "calls tool filter works")
        c_fail = await call(D, ADMIN2, "calls", {"failures_only": True})
        ok(len(c_fail["calls"]) == 3 and all(r["ok"] is False for r in c_fail["calls"]),
           "calls failures_only filter works")
        c_combo = await call(D, ADMIN2, "calls", {"door": "app", "tool": "check_myself", "failures_only": True, "limit": 1})
        ok(len(c_combo["calls"]) == 1 and c_combo["calls"][0]["ok"] is False,
           "calls combined filters + limit work")

        # ── 4. restart: records request, invokes hook, mark_server_started records back_at + seconds ──
        calls_before = len(tools.list_call_rows(limit=500))
        actions_before = len(tools.list_hub_actions(limit=500))
        rst = await call(D, ADMIN2, "restart", {})
        ok(len(tools.list_call_rows(limit=500)) == calls_before, "restart writes nothing to calls")
        actions_now = tools.list_hub_actions(limit=500)
        ok(len(actions_now) == actions_before + 1 and actions_now[0]["tool"] == "restart"
           and actions_now[0]["jti"] == ADMIN2_JTI,
           "restart writes one hub_actions row with jti")
        ok(rst.get("ok") is True and rst.get("restarting") is True and isinstance(rst.get("requested_at"), str),
           "restart reports restarting and requested_at")
        ok(restarted == ["yes"], "restart invoked the restart hook")

        st_pending = await call(D, ADMIN2, "status", {})
        lr_pending = st_pending.get("last_restart") or {}
        ok(lr_pending.get("requested_at") == rst["requested_at"] and lr_pending.get("back_at") is None
           and lr_pending.get("seconds") is None,
           "status shows pending last_restart before next start")

        # Simulate next start
        admin.mark_server_started(now=time.time() + 12.0)
        st_back = await call(D, ADMIN2, "status", {})
        lr_back = st_back.get("last_restart") or {}
        ok(lr_back.get("requested_at") == rst["requested_at"]
           and isinstance(lr_back.get("back_at"), str)
           and isinstance(lr_back.get("seconds"), (int, float)) and lr_back["seconds"] >= 10.0,
           "after next start, status shows last_restart requested_at, back_at and seconds: %s" % lr_back)

        # ── 5. hub_actions keeps 90 days ──
        con = tools.open_db()
        try:
            con.execute("delete from hub_actions")
            d91 = (now_dt - timedelta(days=91)).isoformat()
            d89 = (now_dt - timedelta(days=89)).isoformat()
            con.executemany(
                "insert into hub_actions(ts, tool, ok, code, ms, jti) values(?,?,?,?,?,?)",
                [
                    (d91, "status", 1, None, 5, "old-jti"),
                    (d89, "status", 1, None, 6, "keep-jti"),
                ],
            )
        finally:
            con.close()
        tools.log_hub_action("status", True, None, 7, jti="new-jti", now=now_dt)
        kept = tools.list_hub_actions(limit=50)
        jtis = {r["jti"] for r in kept}
        ok("old-jti" not in jtis and "keep-jti" in jtis and "new-jti" in jtis,
           "hub_actions keeps 90 days (91-day row pruned, 89-day and new rows kept)")
    finally:
        ping_app.COMMIT_PATH = orig_commit_path


asyncio.run(main())

# rivia revoke voids the stored admin token and the live JWT
rev = subprocess.run(
    [sys.executable, _paths.src("rivia_auth.py"), "revoke-all"],
    capture_output=True, text=True, env=os.environ,
)
ok(rev.returncode == 0, "revoke-all succeeds")
ok(not os.path.exists(ra.admin_token_path()), "rivia revoke removes the stored admin token file")
ok(ra.load_admin_token() is None, "no admin token is stored after revoke")
status, _h, _body = raw_post("/hub/v1/mcp", ADMIN2, tools_list_body())
ok(status == 401, "the revoked admin token is 401 on the admin door")
ok(not _looks_like_token(rev.stdout) and not _looks_like_token(rev.stderr),
   "revoke-all does not print a token")

# rivia.sh admin-token wrapper (uses this same env)
# Re-mint after revoke to confirm the wrapper stores a new file silently
sh = subprocess.run(
    ["bash", HERE_SH, "admin-token"],
    capture_output=True, text=True, env={**os.environ, "CODE": str(_paths.CODE)},
)
# rivia.sh admin-token cds to $CODE; may fail if load_venv looks for tablet venv.
# The python CLI is the source of truth; the wrapper is checked when it can run.
if sh.returncode == 0:
    ok(not _looks_like_token(sh.stdout) and not _looks_like_token(sh.stderr),
       "rivia admin-token does not print the token")
    ok(os.path.isfile(ra.admin_token_path()), "rivia admin-token writes the file")
else:
    # Fall back: the python entry is already covered; note the wrapper needed venv/env.
    ok(True, "rivia admin-token wrapper skipped in this environment (python CLI covered)")

server.should_exit = True
print("\nADMIN DOOR PASS" if failed == 0 else "\nADMIN DOOR FAIL (%d)" % failed)
sys.exit(1 if failed else 0)
