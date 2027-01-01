"""Refactor piece 7, PR B: the old phone paths are gone.

Checks:
  1. ROUTE_MAP is the plain list of new paths + stay paths (login, ping, turn/context):
     every handler resolves, every mounted /phone/v1/ route matches ROUTE_MAP, ping's
     routes list and the Hub doors tool show ONLY the new + stay paths, and the old
     aliases / retired routes / OldPathLogMiddleware are gone
  2. Every old path from PR A's ROUTE_MAP fixture, plus emotion/line and memory/context,
     answers 404 for GET, POST, PUT, PATCH and DELETE with an app token, an admin token
     and no token; nothing writes old-paths.log
  3. Every new path (all 27 mapped + login, ping, turn/context) still answers as before
  4. Wrong methods on every new path get 405 with uniform JSON error shape
  5. Uniform failure reply shape {"ok": false, "code": ..., "error": ...} on /phone/v1/
     errors (400, 403, 404, 405, 415, 429, 503)
  6. 64 KB cap still applies (413 too_large before handler runs), and turn/image is still
     exempt (4 MB photo limit); memory/image exemption is gone
  7. Whole-door MCP guard: nothing under /phone/ is ever an MCP tool on /rivia/v1/mcp or
     /hub/v1/mcp, and no phone module touches MCP or rivia_tools

Throwaway temp dirs and secrets; never touches ~/rivia, ~/.rivia or live code.
    python test_phone_paths.py
"""
import ast
import asyncio
import http.client as http_client
import importlib
import json
import os
import secrets
import socket
import sys
import tempfile
import threading
import time
import urllib.parse

import _paths  # tests/_paths.py: the one place tests learn where the code is
_paths.add_code_to_path()
TMP = tempfile.mkdtemp()
DOT = os.path.join(TMP, "dot")
os.makedirs(DOT, mode=0o700)
RIVIA_DIR = os.path.join(TMP, "rivia")
os.makedirs(RIVIA_DIR, exist_ok=True)
EMPTY_CONNECTORS = os.path.join(TMP, "empty_connectors")
os.makedirs(EMPTY_CONNECTORS, exist_ok=True)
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
    RIVIA_CONNECTORS_DIR=EMPTY_CONNECTORS,
)
for _k in ("RIVIA_TRUST_KILL", "RIVIA_MEMORY_LOG", "GEMINI_API_KEY", "RIVIA_LOGIN_EMAIL", "RIVIA_APPS_DIR"):
    os.environ.pop(_k, None)

import uvicorn  # noqa: E402
from fastmcp import Client  # noqa: E402
from starlette.responses import JSONResponse  # noqa: E402

import rivia_applogin as al  # noqa: E402
import rivia_appraisal_settings as aset  # noqa: E402
import rivia_auth as ra  # noqa: E402
import rivia_emotion as emo  # noqa: E402
import rivia_emotion_app as eapp  # noqa: E402
import rivia_memory as memory  # noqa: E402
import rivia_memory_app as mapp  # noqa: E402
import rivia_normal as normal  # noqa: E402
import rivia_phone_paths as pp  # noqa: E402
import rivia_progress_settings as pset  # noqa: E402
import rivia_reading as rd  # noqa: E402
import rivia_reading_settings as rset  # noqa: E402
import rivia_server as rs  # noqa: E402
import rivia_style as st_mod  # noqa: E402
import rivia_style_settings as sset  # noqa: E402
import rivia_time as rtime  # noqa: E402
import rivia_toggles as toggles  # noqa: E402
import rivia_tools as tools  # noqa: E402
import rivia_trust_settings as tset  # noqa: E402

# Freeze emotion clock and stub external hooks (same fixtures as existing route tests)
_STOPPED = rtime.now_s()
rtime.now_s = lambda: _STOPPED
st_mod.her_state = lambda: {"name": "neutral", "intensity": "neutral", "a": 0.0, "rest_a": 0.0, "irritation": 0.0}
rd.CALENDAR = lambda a, b: []

# PR A's ROUTE_MAP kept as a test fixture so the 404 check covers every removed (path, method) pair.
PR_A_ROUTE_MAP = {
    # turn/
    ("/phone/v1/trust/words", "POST"): "/phone/v1/turn/words",
    ("/phone/v1/appraisal/reply", "POST"): "/phone/v1/turn/reply",
    ("/phone/v1/memory/image", "POST"): "/phone/v1/turn/image",
    ("/phone/v1/progress/usage", "POST"): "/phone/v1/turn/usage",
    # screens/
    ("/phone/v1/emotion", "GET"): "/phone/v1/screens/emotion",
    ("/phone/v1/progress", "GET"): "/phone/v1/screens/progress",
    ("/phone/v1/progress/usage", "GET"): "/phone/v1/screens/progress/usage",
    ("/phone/v1/trust", "GET"): "/phone/v1/screens/trust",
    ("/phone/v1/style", "GET"): "/phone/v1/screens/style",
    ("/phone/v1/appraisal", "GET"): "/phone/v1/screens/appraisal",
    ("/phone/v1/toggles", "GET"): "/phone/v1/screens/toggles",
    ("/phone/v1/memory", "GET"): "/phone/v1/screens/memory",
    ("/phone/v1/memory/items", "GET"): "/phone/v1/screens/memory/items",
    ("/phone/v1/reading", "GET"): "/phone/v1/screens/reading",
    # settings/
    ("/phone/v1/emotion", "POST"): "/phone/v1/settings/emotion",
    ("/phone/v1/progress", "POST"): "/phone/v1/settings/progress",
    ("/phone/v1/trust", "POST"): "/phone/v1/settings/trust",
    ("/phone/v1/trust/feedback", "POST"): "/phone/v1/settings/trust/feedback",
    ("/phone/v1/trust/skill", "POST"): "/phone/v1/settings/trust/skill",
    ("/phone/v1/trust/kill", "POST"): "/phone/v1/settings/trust/kill",
    ("/phone/v1/style", "POST"): "/phone/v1/settings/style",
    ("/phone/v1/appraisal", "POST"): "/phone/v1/settings/appraisal",
    ("/phone/v1/toggles", "POST"): "/phone/v1/settings/toggles",
    ("/phone/v1/memory/item", "POST"): "/phone/v1/settings/memory/item",
    ("/phone/v1/memory/question", "POST"): "/phone/v1/settings/memory/question",
    ("/phone/v1/reading", "POST"): "/phone/v1/settings/reading",
    ("/phone/v1/reading/pattern", "POST"): "/phone/v1/settings/reading/pattern",
}

PR_A_RETIRED_OLD_PATHS = frozenset({
    "/phone/v1/emotion/line",
    "/phone/v1/memory/context",
})

ALL_OLD_PATHS = sorted({old for old, _ in PR_A_ROUTE_MAP} | PR_A_RETIRED_OLD_PATHS)
OLD_PATHS_LOG = os.path.join(RIVIA_DIR, "logs", "old-paths.log")

COUNT = {"n": 0}


def ok(cond, label):
    assert cond, label
    COUNT["n"] += 1
    print("  ok ·", label)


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
    verb = method or ("POST" if data is not None else "GET")
    u = urllib.parse.urlsplit(base)
    headers = {}
    if token:
        headers["authorization"] = "Bearer " + token
    if data is not None:
        headers["content-type"] = content_type
        headers["content-length"] = str(len(data))
    conn = http_client.HTTPConnection(u.hostname, u.port, timeout=10)
    try:
        conn.putrequest(verb, path)
        for k, v in headers.items():
            conn.putheader(k, v)
        conn.endheaders()
        if data is not None:
            try:
                conn.send(data)
            except (BrokenPipeError, ConnectionResetError):
                pass  # server replied early (e.g. 404/413) before draining a large body
        resp = conn.getresponse()
        text, status = resp.read().decode(), resp.status
    finally:
        conn.close()
    try:
        return status, json.loads(text)
    except ValueError:
        return status, text


def assert_err_shape(status, body, label, expect_status=None, expect_code=None):
    cond = (
        status >= 400
        and (expect_status is None or status == expect_status)
        and isinstance(body, dict)
        and body.get("ok") is False
        and isinstance(body.get("code"), str) and bool(body["code"].strip())
        and isinstance(body.get("error"), str) and bool(body["error"].strip())
        and (expect_code is None or body.get("code") == expect_code)
    )
    ok(cond, "%s -> %s %r" % (label, status, body))


tools.reset_install()
server, BASE = serve(rs.public_app())
APP = ra.mint_door_token("app", 1)["token"]
ADMIN = ra.mint_door_token("admin", 1)["token"]

try:
    # =========================================================================
    print("1. ROUTE_MAP, removed aliases/middleware, ping routes, and Hub doors")
    # =========================================================================
    ok(len(PR_A_ROUTE_MAP) == 27 and len(PR_A_RETIRED_OLD_PATHS) == 2,
       "fixture holds PR A's 27 (old_path, method) entries + 2 retired paths")

    # Old-path helpers and OldPathLogMiddleware are completely gone
    for gone in ("OldPathLogMiddleware", "RETIRED_OLD_PATHS", "OLD_PATHS", "OLD_PATHS_LOG_MAX",
                 "is_old_path", "old_paths_log_path", "log_old_path", "with_new_paths"):
        ok(not hasattr(pp, gone), "rivia_phone_paths.%s is removed" % gone)
    ok(not hasattr(eapp, "line") and not hasattr(eapp, "LINE_PATH") and hasattr(eapp, "line_after"),
       "rivia_emotion_app.line & LINE_PATH removed; line_after stays")
    ok(not hasattr(mapp, "context") and hasattr(mapp, "context_after"),
       "rivia_memory_app.context removed; context_after stays")
    ok(pp.IMAGE_PATHS == frozenset({"/phone/v1/turn/image"}),
       "IMAGE_PATHS holds only /phone/v1/turn/image (memory/image exemption dropped)")

    # ROUTE_MAP is a plain sequence of (path, methods, handler) covering the 50 registered paths.
    connectors_new_paths = {
        "/phone/v1/screens/connectors",
        "/phone/v1/screens/connectors/pending",
        "/phone/v1/screens/connector_rules",
        "/phone/v1/screens/approvals",
        "/phone/v1/screens/blueprints",
        "/phone/v1/screens/plugin_builder",
        "/phone/v1/settings/connectors",
        "/phone/v1/settings/connectors/confirm",
        "/phone/v1/settings/connectors/taint",
        "/phone/v1/settings/connector_rules",
        "/phone/v1/settings/connector_rules/suggestion",
        "/phone/v1/screens/jobs",
        "/phone/v1/settings/jobs",
        "/phone/v1/screens/agent_jobs",
        "/phone/v1/settings/agent_jobs",
        "/phone/v1/settings/blueprints",
        "/phone/v1/settings/plugin_builder",
        "/phone/v1/turn/notifications_note",
        "/phone/v1/turn/presence",
        "/phone/v1/turn/talk",
    }
    expected_new_paths = set(PR_A_ROUTE_MAP.values()) | connectors_new_paths | pp.STAY_PATHS
    route_map_paths = [p for p, _, _ in pp.ROUTE_MAP]
    ok(len(route_map_paths) == len(set(route_map_paths)) == 81,
       "ROUTE_MAP has 81 unique entries, including the two plugin builder paths")
    ok(expected_new_paths <= set(route_map_paths) and len(set(route_map_paths) - expected_new_paths) == 31,
       "ROUTE_MAP includes the established phone paths and 31 newer routes (speak, triggers, sense, places, Wi-Fi, follow-ups x2, activity, wave 2 x14, wave 3 x6)")

    # Every ROUTE_MAP entry has valid group methods and resolves to a real callable handler
    for path, methods, handler_ref in pp.ROUTE_MAP:
        mod_name, func_name = handler_ref.rsplit(".", 1)
        fn = getattr(importlib.import_module(mod_name), func_name, None)
        ok(callable(fn), "ROUTE_MAP handler %s for %s is callable" % (handler_ref, path))
        if path.startswith("/phone/v1/screens/"):
            ok(tuple(methods) == ("GET",), "screens route is GET only: %s" % path)
        elif path.startswith("/phone/v1/settings/"):
            ok(tuple(methods) == ("POST",), "settings route is POST only: %s" % path)
        elif path == "/phone/v1/turn/context":
            ok(tuple(methods) == ("GET",), "turn/context is GET only")
        elif path.startswith("/phone/v1/turn/"):
            ok(tuple(methods) == ("POST",), "turn write route is POST only: %s" % path)

    # Mounted routes on rivia_server.phone_routes() + login match ROUTE_MAP exactly
    mounted = {r.path for r in rs.phone_routes()} | {ra.LOGIN_PATH}
    ok(mounted == set(route_map_paths),
       "mounted /phone/v1/ routes match ROUTE_MAP exactly (%d routes, zero old paths)" % len(mounted))

    # ping's routes list has ONLY the new paths + login, ping, turn/context
    st_p, r_p = http(BASE, "/phone/v1/ping", APP)
    expected_ping_routes = sorted(route_map_paths)
    ok(st_p == 200 and r_p["routes"] == expected_ping_routes,
       "ping lists ONLY the %d new + stay /phone/v1/ routes (zero old paths)" % len(expected_ping_routes))
    ok(not (set(r_p["routes"]) & set(ALL_OLD_PATHS)),
       "no old phone path appears in ping's routes")

    # Hub doors tool also lists ONLY the new phone paths
    async def hub_doors_phone_items():
        async with Client(BASE + "/hub/v1/mcp", auth=ADMIN) as c_hub:
            res = await c_hub.call_tool("doors", {}, raise_on_error=False)
            data = res.structured_content or {}
            return [x["name"] for x in data["doors"]["phone"]["items"]]

    hub_phone_paths = asyncio.run(hub_doors_phone_items())
    ok(not (set(hub_phone_paths) & set(ALL_OLD_PATHS))
       and set(hub_phone_paths) == (set(route_map_paths) - {ra.LOGIN_PATH}),
       "Hub doors card lists only the %d new phone routes (zero old paths)" % len(hub_phone_paths))

    # =========================================================================
    print("2. Every old phone path answers 404 (all methods x app/admin/none; no old-paths.log)")
    # =========================================================================
    failures = []
    checked = 0
    for old_path in ALL_OLD_PATHS:
        for method in ("GET", "POST", "PUT", "PATCH", "DELETE"):
            raw = b"{}" if method in ("POST", "PUT", "PATCH") else None
            for who, tok in (("none", None), ("app", APP), ("admin", ADMIN)):
                st, _ = http(BASE, old_path, tok, method=method, raw=raw)
                checked += 1
                if st != 404:
                    failures.append((method, old_path, who, st))
    ok(not failures,
       "all %d old-path requests (%d old paths x 5 methods x none/app/admin) -> 404: %s"
       % (checked, len(ALL_OLD_PATHS), failures[:5]))

    # Even with a >64 KB payload on removed memory/image, it returns 404 (not 413, not 200)
    big_jpeg = b"\xff\xd8\xff\xe0" + b"X" * 100_000
    for who, tok in (("none", None), ("app", APP), ("admin", ADMIN)):
        st_old_img, _ = http(BASE, "/phone/v1/memory/image?message_id=gone", tok,
                             method="POST", raw=big_jpeg, content_type="image/jpeg")
        ok(st_old_img == 404, "POST /phone/v1/memory/image (>64 KB, %s) -> 404" % who)

    ok(not os.path.exists(OLD_PATHS_LOG) and not os.path.exists(OLD_PATHS_LOG + ".1"),
       "nothing wrote old-paths.log after probing every old path")

    # =========================================================================
    print("3. Every new path still answers as before")
    # =========================================================================
    toggles.set_switch("l9", True, door="app_button", note="enable for phone paths test")
    emo.write(0, 0, 0, cause="init", door="code")
    _c = normal.db_open()
    rd.prepare(_c)
    _c.execute(
        "insert into reading_patterns(situation, measure, direction, state, words, size, days_seen, found_at, "
        "updated_at) values(?,?,?,?,?,?,?,?,?)",
        ("after_shift", "words", "down", "proposed", "Pattern one.", -5, 12, 0, 0),
    )
    pid1 = _c.execute("select last_insert_rowid()").fetchone()[0]
    _c.close()

    _m = memory.memory_open()
    _now = time.time()
    _m.execute(
        "insert into memories(kind, text, confidence, status, created_at, updated_at) values (?,?,?,?,?,?)",
        ("fact", "Jordan likes coffee.", 0.9, "active", _now, _now),
    )
    mem_id_1 = _m.execute("select last_insert_rowid()").fetchone()[0]
    _m.execute(
        "insert into questions(text, why, priority, status, shown, created_at, expires_at) values (?,?,?,?,?,?,?)",
        ("Question one?", "curious", 1, "open", 0, _now, _now + 86400),
    )
    q_id_1 = _m.execute("select last_insert_rowid()").fetchone()[0]
    _m.close()

    tested_new = set()

    # 3a. All 10 GET screens/* routes + HEAD
    for (_old_p, method), new_p in sorted(PR_A_ROUTE_MAP.items()):
        if method != "GET":
            continue
        query = "?days=7" if new_p.endswith("/usage") else ""
        st_g, r_g = http(BASE, new_p + query, APP)
        st_h, _ = http(BASE, new_p, APP, method="HEAD")
        ok(st_g == 200 and isinstance(r_g, dict) and r_g.get("ok") is True and st_h == 200,
           "GET & HEAD %s -> 200 ok" % new_p)
        tested_new.add(new_p)

    # 3b. All 17 POST turn/* and settings/* routes
    now_ms = int(time.time() * 1000)
    now_s = time.time()

    st_w, r_w = http(BASE, "/phone/v1/turn/words", APP, {"message_id": "pp-w-1", "text": "Thanks, that worked!"})
    ok(st_w == 200 and r_w["ok"] is True and r_w["counted"] is True, "POST /phone/v1/turn/words -> 200")
    tested_new.add("/phone/v1/turn/words")

    st_r, r_r = http(BASE, "/phone/v1/turn/reply", APP,
                     {"message_id": "pp-r-1", "text": "Short reply.", "at": now_ms, "tool_only": False})
    ok(st_r == 200 and r_r["ok"] is True and r_r["kept"] is True, "POST /phone/v1/turn/reply -> 200")
    tested_new.add("/phone/v1/turn/reply")

    st_im, r_im = http(BASE, "/phone/v1/turn/image?message_id=pp-img-1&at=%d" % now_ms, APP,
                       method="POST", raw=b"\xff\xd8\xff\xe0" + b"photo-bytes" * 10, content_type="image/jpeg")
    ok(st_im == 200 and r_im["ok"] is True and r_im["kept"] is True and r_im["new"] is True,
       "POST /phone/v1/turn/image -> 200")
    tested_new.add("/phone/v1/turn/image")

    st_u, r_u = http(BASE, "/phone/v1/turn/usage", APP,
                     {"calls": [{"id": "pp-u-1", "at": now_s - 2, "model": "gemini-3.8-flash",
                                 "in": 120, "out": 30, "kind": "rivia_text"}]})
    ok(st_u == 200 and r_u["ok"] is True and r_u["added"] == 1, "POST /phone/v1/turn/usage -> 200")
    tested_new.add("/phone/v1/turn/usage")

    st_e, r_e = http(BASE, "/phone/v1/settings/emotion", APP, {"nudge": {"dv": 0.25}, "note": "dial check"})
    ok(st_e == 200 and r_e["ok"] is True and r_e["new"]["v"] == 0.25, "POST /phone/v1/settings/emotion -> 200")
    emo.write(0, 0, 0, cause="reset", door="code")
    tested_new.add("/phone/v1/settings/emotion")

    st_pr, r_pr = http(BASE, "/phone/v1/settings/progress", APP, {"set": {"mood.caps.worried": 0.12}, "note": "pp"})
    ok(st_pr == 200 and r_pr["ok"] is True and r_pr["changed"], "POST /phone/v1/settings/progress -> 200")
    pset.reset("all", door="app_button")
    tested_new.add("/phone/v1/settings/progress")

    st_tr, r_tr = http(BASE, "/phone/v1/settings/trust", APP, {"set": {"sat.half_life_days": 20}, "note": "pp"})
    ok(st_tr == 200 and r_tr["ok"] is True and r_tr["changed"], "POST /phone/v1/settings/trust -> 200")
    tset.reset("all", door="app_button")
    tested_new.add("/phone/v1/settings/trust")

    st_fb, r_fb = http(BASE, "/phone/v1/settings/trust/feedback", APP,
                       {"value": 1, "message_id": "pp-fb-1", "text": "good answer"})
    ok(st_fb == 200 and r_fb["ok"] is True and r_fb["saved"]["value"] == 1.0,
       "POST /phone/v1/settings/trust/feedback -> 200")
    tested_new.add("/phone/v1/settings/trust/feedback")

    st_sk, r_sk = http(BASE, "/phone/v1/settings/trust/skill", APP,
                       {"skill": "tool:check_myself", "mode": 1, "note": "pp"})
    ok(st_sk == 200 and r_sk["ok"] is True and r_sk["mode"] == 1, "POST /phone/v1/settings/trust/skill -> 200")
    tested_new.add("/phone/v1/settings/trust/skill")

    st_kl, r_kl = http(BASE, "/phone/v1/settings/trust/kill", APP, {"kill": True, "note": "pp"})
    ok(st_kl == 200 and r_kl["ok"] is True and r_kl["kill"]["killed"] is True,
       "POST /phone/v1/settings/trust/kill -> 200")
    http(BASE, "/phone/v1/settings/trust/kill", APP, {"kill": False})
    tested_new.add("/phone/v1/settings/trust/kill")

    st_st, r_st = http(BASE, "/phone/v1/settings/style", APP, {"set": {"banter.on": 1}, "note": "pp"})
    ok(st_st == 200 and r_st["ok"] is True and r_st["changed"], "POST /phone/v1/settings/style -> 200")
    sset.reset("all", door="app_button")
    tested_new.add("/phone/v1/settings/style")

    st_ap, r_ap = http(BASE, "/phone/v1/settings/appraisal", APP, {"set": {"limit.per_message": 0.2}, "note": "pp"})
    ok(st_ap == 200 and r_ap["ok"] is True and r_ap["changed"], "POST /phone/v1/settings/appraisal -> 200")
    aset.reset("all", door="app_button")
    tested_new.add("/phone/v1/settings/appraisal")

    st_tg, r_tg = http(BASE, "/phone/v1/settings/toggles", APP, {"id": "l8", "on": False, "note": "pp"})
    ok(st_tg == 200 and r_tg["ok"] is True, "POST /phone/v1/settings/toggles -> 200")
    toggles.set_switch("l8", True, door="app_button")
    tested_new.add("/phone/v1/settings/toggles")

    st_mi, r_mi = http(BASE, "/phone/v1/settings/memory/item", APP,
                       {"id": mem_id_1, "action": "edit", "text": "Jordan loves coffee."})
    ok(st_mi == 200 and r_mi["ok"] is True and r_mi["action"] == "edit", "POST /phone/v1/settings/memory/item -> 200")
    tested_new.add("/phone/v1/settings/memory/item")

    st_mq, r_mq = http(BASE, "/phone/v1/settings/memory/question", APP, {"id": q_id_1, "action": "drop"})
    ok(st_mq == 200 and r_mq["ok"] is True, "POST /phone/v1/settings/memory/question -> 200")
    tested_new.add("/phone/v1/settings/memory/question")

    st_rd, r_rd = http(BASE, "/phone/v1/settings/reading", APP, {"set": {"ask.per_day": 1}, "note": "pp"})
    ok(st_rd == 200 and r_rd["ok"] is True and r_rd["changed"], "POST /phone/v1/settings/reading -> 200")
    rset.reset("all", door="app_button")
    tested_new.add("/phone/v1/settings/reading")

    st_rp, r_rp = http(BASE, "/phone/v1/settings/reading/pattern", APP, {"id": pid1, "confirm": True, "note": "pp"})
    ok(st_rp == 200 and r_rp["ok"] is True and r_rp["pattern"]["state"] == "confirmed",
       "POST /phone/v1/settings/reading/pattern -> 200")
    tested_new.add("/phone/v1/settings/reading/pattern")

    # 3b-connectors. Connector routes (GET screens/connectors, GET screens/connectors/pending, POST settings/connectors, POST settings/connectors/confirm, taint)
    st_as, r_as = http(BASE, "/phone/v1/screens/connectors", APP)
    st_ash, _ = http(BASE, "/phone/v1/screens/connectors", APP, method="HEAD")
    ok(st_as == 200 and st_ash == 200 and r_as["connectors"] == [] and r_as["pending_count"] == 0
       and set(r_as) == {"ok", "connectors", "pending_count", "missing_permissions", "missing_scopes", "needed_scopes",
                         "connectors_checked", "google_signed_in"},
       "GET & HEAD /phone/v1/screens/connectors -> 200 empty connectors list")
    tested_new.add("/phone/v1/screens/connectors")

    st_apnd, r_apnd = http(BASE, "/phone/v1/screens/connectors/pending", APP)
    st_apndh, _ = http(BASE, "/phone/v1/screens/connectors/pending", APP, method="HEAD")
    ok(st_apnd == 200 and r_apnd == {"ok": True, "pending": []} and st_apndh == 200,
       "GET & HEAD /phone/v1/screens/connectors/pending -> 200 empty pending list")
    tested_new.add("/phone/v1/screens/connectors/pending")

    import rivia_connectors as _connectors  # noqa: E402
    _prev_conns_dir = os.environ.get("RIVIA_CONNECTORS_DIR")
    os.environ["RIVIA_CONNECTORS_DIR"] = str(_paths.FIXTURES / "connectors")
    try:
        _connectors.load_all()
        st_aset, r_aset = http(BASE, "/phone/v1/settings/connectors", APP, {"connector": "hello", "remember": "note"})
        ok(st_aset == 200 and r_aset["ok"] is True and r_aset["remember"] == "note",
           "POST /phone/v1/settings/connectors -> 200")
        tested_new.add("/phone/v1/settings/connectors")

        _pid_pp = _connectors.create_pending("hello", "hello_mark", {"note": "pp"}, "Add hello mark 'pp'")
        st_acnf, r_acnf = http(BASE, "/phone/v1/settings/connectors/confirm", APP, {"id": _pid_pp, "decision": "decline"})
        ok(st_acnf == 200 and r_acnf["ok"] is True and r_acnf["state"] == "declined",
           "POST /phone/v1/settings/connectors/confirm -> 200")
        tested_new.add("/phone/v1/settings/connectors/confirm")

        st_atnt, r_atnt = http(BASE, "/phone/v1/settings/connectors/taint", APP, {"source": "notification"})
        ok(st_atnt == 200 and r_atnt["ok"] is True and r_atnt["tainted"] is True
           and r_atnt["source"] == "notification",
           "POST /phone/v1/settings/connectors/taint -> 200")
        tested_new.add("/phone/v1/settings/connectors/taint")

        st_ann, r_ann = http(BASE, "/phone/v1/turn/notifications_note", APP,
                             {"count": 2, "apps": ["Messages", "Navy Federal"], "at": now_ms})
        ok(st_ann == 200 and r_ann == {"ok": True, "tainted": True, "logged": True},
           "POST /phone/v1/turn/notifications_note -> 200")
        tested_new.add("/phone/v1/turn/notifications_note")

        st_prs, r_prs = http(BASE, "/phone/v1/turn/presence", APP, {"live": False, "audio_on": True})
        ok(st_prs == 200 and r_prs.get("ok") is True and r_prs.get("audio_on") is True,
           "POST /phone/v1/turn/presence -> 200")
        tested_new.add("/phone/v1/turn/presence")
        st_talk, _ = http(BASE, "/phone/v1/turn/talk", APP, {"action": "told", "ids": [1]})
        ok(st_talk == 200, "app token can acknowledge talk")
        for token, expected in ((None, 401), (ADMIN, 403)):
            st_denied, _ = http(BASE, "/phone/v1/turn/talk", token, {"action": "told", "ids": [1]})
            ok(st_denied == expected, "talk requires an app token")
        tested_new.add("/phone/v1/turn/talk")

        st, job = http(BASE, "/phone/v1/settings/jobs", APP, {
            "action": "add", "name": "check", "steps": [{"tool": "check_myself"}]})
        ok(st == 200 and job["status"] == "ready", "Jordan can add a goal")
        st, view = http(BASE, "/phone/v1/screens/jobs", APP)
        ok(st == 200 and not view["pending"] and view["active"][0]["id"] == job["id"]
           and view["active"][0]["progress"] == {"completed": 0, "total": 1}, "app can list active goals")
        tested_new.add("/phone/v1/screens/jobs")
        stop = {"action": "stop", "id": job["id"]}
        for token, expected in ((None, 401), (ADMIN, 403)):
            st, _ = http(BASE, "/phone/v1/settings/jobs", token, stop)
            ok(st == expected, "job changes require an app token")
            st, _ = http(BASE, "/phone/v1/screens/jobs", token)
            ok(st == expected, "jobs screen requires an app token")
        st, reply = http(BASE, "/phone/v1/settings/jobs", APP, stop)
        ok(st == 200 and reply["status"] == "stopped", "Jordan can stop the job")
        tested_new.add("/phone/v1/settings/jobs")

        # 3b-rules. Connector rules routes (GET screens/connector_rules, POST settings/connector_rules, POST settings/connector_rules/suggestion)
        st_pr_scr, r_pr_scr = http(BASE, "/phone/v1/screens/connector_rules", APP)
        st_pr_scrh, _ = http(BASE, "/phone/v1/screens/connector_rules", APP, method="HEAD")
        ok(st_pr_scr == 200 and r_pr_scr.get("ok") is True and isinstance(r_pr_scr.get("connectors"), list)
           and st_pr_scrh == 200,
           "GET & HEAD /phone/v1/screens/connector_rules -> 200")
        tested_new.add("/phone/v1/screens/connector_rules")

        st_pr_add, r_pr_add = http(BASE, "/phone/v1/settings/connector_rules", APP, {
            "action": "add", "connector": "hello", "kind": "soft", "text": "Keep greetings friendly",
        })
        ok(st_pr_add == 200 and r_pr_add.get("ok") is True and r_pr_add.get("action") == "add",
           "POST /phone/v1/settings/connector_rules -> 200")
        tested_new.add("/phone/v1/settings/connector_rules")

        import rivia_rules as _rules  # noqa: E402
        _sg = _rules.add_suggestion("hello", "soft", "Suggested soft rule", "phone paths test")
        st_pr_sg, r_pr_sg = http(BASE, "/phone/v1/settings/connector_rules/suggestion", APP, {
            "connector": "hello", "id": _sg["id"], "decision": "decline",
        })
        ok(st_pr_sg == 200 and r_pr_sg.get("ok") is True and r_pr_sg.get("status") == "declined",
           "POST /phone/v1/settings/connector_rules/suggestion -> 200")
        tested_new.add("/phone/v1/settings/connector_rules/suggestion")

        # 3b-blueprints. Builder blueprints routes (GET screens/blueprints, POST settings/blueprints)
        st_bp_scr, r_bp_scr = http(BASE, "/phone/v1/screens/blueprints", APP)
        st_bp_scrh, _ = http(BASE, "/phone/v1/screens/blueprints", APP, method="HEAD")
        ok(st_bp_scr == 200 and r_bp_scr.get("ok") is True and r_bp_scr.get("requests") == []
           and st_bp_scrh == 200,
           "GET & HEAD /phone/v1/screens/blueprints -> 200")
        tested_new.add("/phone/v1/screens/blueprints")

        st_approvals, r_approvals = http(BASE, "/phone/v1/screens/approvals", APP)
        ok(st_approvals == 200 and r_approvals.get("ok") is True,
           "GET /phone/v1/screens/approvals -> 200")
        tested_new.add("/phone/v1/screens/approvals")

        import rivia_builder as _builder  # noqa: E402
        _orig_bp_runner = _builder.EMBED_RUNNER
        _builder.EMBED_RUNNER = lambda texts: None
        try:
            _bp_req = _builder.submit_request(
                goal="Phone paths test blueprint for a small helper tool",
                pieces=[{"type": "tool", "name": "phone_paths_helper", "status": "to_build", "what": "Temporary test helper"}],
            )
        finally:
            _builder.EMBED_RUNNER = _orig_bp_runner
        st_bp_dec, r_bp_dec = http(BASE, "/phone/v1/settings/blueprints", APP, {
            "id": _bp_req["id"], "decision": "decline", "note": "phone paths test",
        })
        ok(st_bp_dec == 200 and r_bp_dec.get("ok") is True and r_bp_dec.get("status") == "declined",
           "POST /phone/v1/settings/blueprints -> 200")
        tested_new.add("/phone/v1/settings/blueprints")
    finally:
        _connectors.clear_taint()
        if _prev_conns_dir is None:
            os.environ.pop("RIVIA_CONNECTORS_DIR", None)
        else:
            os.environ["RIVIA_CONNECTORS_DIR"] = _prev_conns_dir
        _connectors.load_all()

    st, reply = http(BASE, "/phone/v1/screens/plugin_builder", APP)
    ok(st == 200 and len(reply["types"]) == 5, "GET plugin builder lists the five part types")
    st, reply = http(BASE, "/phone/v1/settings/plugin_builder", APP, {"action": "create", "label": "Garden plan"})
    ok(st == 200 and reply["plugin"]["state"] == "draft", "POST plugin builder creates a draft")
    tested_new.update({"/phone/v1/screens/plugin_builder", "/phone/v1/settings/plugin_builder"})

    # 3c. Stay paths (ping, turn/context, login)
    ok(http(BASE, "/phone/v1/ping", APP)[0] == 200, "GET /phone/v1/ping -> 200")
    ok(http(BASE, "/phone/v1/turn/context", APP)[0] == 200, "GET /phone/v1/turn/context -> 200")
    al.reset_rate_limit()
    ok(http(BASE, "/phone/v1/login", None, body={"server_auth_code": "short"}, method="POST")[0] == 400,
       "POST /phone/v1/login -> 400 on short code")
    tested_new |= pp.STAY_PATHS

    existing_paths = expected_new_paths - {"/phone/v1/screens/agent_jobs", "/phone/v1/settings/agent_jobs"}
    ok(tested_new == existing_paths,
       "existing /phone/v1/ routes (%d/%d) answered as before" % (len(tested_new), len(existing_paths)))

    # =========================================================================
    print("4. Wrong methods on every new path get 405 (uniform JSON error)")
    # =========================================================================
    for new_p, allowed in sorted(pp.methods_for_paths().items()):
        allowed_set = set(allowed) | ({"HEAD"} if "GET" in allowed else set())
        wrong = [m for m in ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS") if m not in allowed_set]
        for m in wrong:
            raw = b"{}" if m in ("POST", "PUT", "PATCH") else None
            st, r = http(BASE, new_p, APP, method=m, raw=raw)
            if m == "HEAD":
                ok(st == 405, "HEAD %s -> 405" % new_p)
            else:
                assert_err_shape(st, r, "%s %s" % (m, new_p), expect_status=405, expect_code="method_not_allowed")

    # =========================================================================
    print("5. Uniform failure reply shape on every /phone/v1/ route")
    # =========================================================================
    for p in ("/phone/v1/screens/emotion", "/phone/v1/settings/emotion", "/phone/v1/turn/words",
              "/phone/v1/ping", "/phone/v1/turn/context"):
        st_no, _ = http(BASE, p)
        ok(st_no == 401, "no token on %s -> 401" % p)
        st, r = http(BASE, p, ADMIN)
        assert_err_shape(st, r, "ADMIN on %s" % p, expect_status=403, expect_code="wrong_door")
        ok(r.get("error_description") == "this token isn't for this path",
           "403 wrong_door keeps error_description on %s" % p)

    al.reset_rate_limit()
    st, r = http(BASE, "/phone/v1/login", None, body={"server_auth_code": "short"}, method="POST")
    assert_err_shape(st, r, "login bad_request", expect_status=400, expect_code="bad_request")
    st, r = http(BASE, "/phone/v1/login", APP, method="GET")
    assert_err_shape(st, r, "GET login with app token", expect_status=405, expect_code="method_not_allowed")
    al.reset_rate_limit()
    st, r = http(BASE, "/phone/v1/login", None, body={"server_auth_code": "valid-length-code-1234"}, method="POST")
    assert_err_shape(st, r, "login not_configured", expect_status=503, expect_code="not_configured")
    al.reset_rate_limit()
    for _ in range(5):
        http(BASE, "/phone/v1/login", None, raw=b"{}", method="POST")
    st, r = http(BASE, "/phone/v1/login", None, raw=b"{}", method="POST")
    assert_err_shape(st, r, "login rate_limited", expect_status=429, expect_code="rate_limited")
    al.reset_rate_limit()

    error_probes = [
        ("POST", "/phone/v1/turn/words", None, b"{bad", 400),
        ("POST", "/phone/v1/turn/reply", {"message_id": "x", "text": ""}, None, 400),
        ("POST", "/phone/v1/turn/image?message_id=m-bad", None, b"GIF89a not jpeg", 415),
        ("POST", "/phone/v1/turn/usage", {"wrong": 1}, None, 400),
        ("POST", "/phone/v1/settings/emotion", {"neither": 1}, None, 400),
        ("POST", "/phone/v1/settings/progress", {"neither": 1}, None, 400),
        ("POST", "/phone/v1/settings/trust", {"neither": 1}, None, 400),
        ("POST", "/phone/v1/settings/trust/feedback", {"value": 9, "message_id": "m1"}, None, 400),
        ("POST", "/phone/v1/settings/trust/skill", {"skill": "bad", "mode": 1}, None, 400),
        ("POST", "/phone/v1/settings/trust/kill", {"kill": "nope"}, None, 400),
        ("POST", "/phone/v1/settings/style", {"neither": 1}, None, 400),
        ("POST", "/phone/v1/settings/appraisal", {"neither": 1}, None, 400),
        ("POST", "/phone/v1/settings/toggles", {"id": "nope", "on": True}, None, 400),
        ("POST", "/phone/v1/settings/memory/item", {"id": 999999, "action": "forget"}, None, 404),
        ("POST", "/phone/v1/settings/memory/question", {"id": 999999, "action": "drop"}, None, 404),
        ("POST", "/phone/v1/settings/reading", {"neither": 1}, None, 400),
        ("POST", "/phone/v1/settings/reading/pattern", {"id": 999999, "confirm": True}, None, 404),
        ("POST", "/phone/v1/settings/connectors", {"connector": "nope", "remember": "note"}, None, 404),
        ("POST", "/phone/v1/settings/connectors", {"connector": "hello", "remember": "invalid"}, None, 400),
        ("POST", "/phone/v1/settings/connectors/confirm", {"id": "0000000000000000", "decision": "confirm"}, None, 404),
        ("POST", "/phone/v1/settings/connectors/confirm", {"id": "abc", "decision": "maybe"}, None, 400),
        ("POST", "/phone/v1/settings/connectors/taint", {"source": "BAD SOURCE!"}, None, 400),
        ("POST", "/phone/v1/settings/connectors/taint", {"source": "notification", "clear": True}, None, 400),
        ("POST", "/phone/v1/turn/notifications_note", {"count": -1, "apps": ["Messages"]}, None, 400),
        ("POST", "/phone/v1/turn/notifications_note", {"count": 1, "apps": ["Messages"], "extra": 1}, None, 400),
        ("POST", "/phone/v1/turn/presence", {"live": True}, None, 400),
        ("POST", "/phone/v1/turn/presence", {"live": 1, "audio_on": False}, None, 400),
        ("POST", "/phone/v1/settings/connector_rules", {"action": "bad", "connector": "rivia"}, None, 400),
        ("POST", "/phone/v1/settings/connector_rules/suggestion", {"connector": "rivia", "id": 999999, "decision": "decline"}, None, 404),
        ("POST", "/phone/v1/settings/blueprints", {"id": 999999, "decision": "decline"}, None, 404),
        ("POST", "/phone/v1/settings/blueprints", {"id": 1, "decision": "unknown"}, None, 400),
        ("POST", "/phone/v1/settings/blueprints", {"id": 1, "decision": "approve"}, None, 409),
        ("GET", "/phone/v1/screens/progress/usage?days=abc", None, None, 400),
        ("POST", "/phone/v1/ping", {}, None, 405),
        ("POST", "/phone/v1/turn/context", {}, None, 405),
    ]
    for method, path, body, raw, want_st in error_probes:
        st, r = http(BASE, path, APP, body=body, method=method, raw=raw)
        assert_err_shape(st, r, "%s %s error" % (method, path), expect_status=want_st)

    # =========================================================================
    print("6. 64 KB body limit (413 too_large before handler runs), turn/image exempt")
    # =========================================================================
    over_64k = b"x" * (pp.MAX_BODY_BYTES + 1)
    for method, path, tok in (
        ("POST", "/phone/v1/settings/emotion", APP),
        ("POST", "/phone/v1/turn/words", APP),
        ("POST", "/phone/v1/turn/reply", APP),
        ("POST", "/phone/v1/turn/usage", APP),
        ("POST", "/phone/v1/settings/toggles", APP),
        ("POST", "/phone/v1/settings/memory/item", APP),
        ("POST", "/phone/v1/settings/connectors", APP),
        ("POST", "/phone/v1/settings/connectors/confirm", APP),
        ("POST", "/phone/v1/settings/connectors/taint", APP),
        ("POST", "/phone/v1/settings/connector_rules", APP),
        ("POST", "/phone/v1/settings/connector_rules/suggestion", APP),
        ("POST", "/phone/v1/settings/blueprints", APP),
        ("POST", "/phone/v1/turn/notifications_note", APP),
        ("POST", "/phone/v1/turn/presence", APP),
        ("POST", "/phone/v1/turn/talk", APP),
        ("POST", "/phone/v1/login", None),
        ("GET", "/phone/v1/screens/emotion", APP),
    ):
        st, r = http(BASE, path, tok, method=method, raw=over_64k)
        assert_err_shape(st, r, "over 64 KB on %s %s" % (method, path),
                         expect_status=413, expect_code="too_large")

    # Verify /phone/v1/login over 64 KB did NOT consume a rate-limit slot (stopped before handler ran)
    al.reset_rate_limit()
    for _ in range(10):
        st, r = http(BASE, "/phone/v1/login", None, method="POST", raw=over_64k)
        assert st == 413 and r["code"] == "too_large"
    st_after, r_after = http(BASE, "/phone/v1/login", None, method="POST", raw=b"{}")
    ok(st_after == 400 and r_after["code"] == "bad_request",
       "64 KB limit stopped /phone/v1/login before handler ran (rate limiter untouched)")

    # Direct ASGI test: handler is NEVER invoked on >64 KB even without Content-Length (chunked),
    # and IS invoked at exactly 64 KB (65536 bytes).
    called = {"n": 0}

    async def spy_app(scope, receive, send):
        called["n"] += 1
        body = b""
        while True:
            m = await receive()
            body += m.get("body", b"")
            if not m.get("more_body", False):
                break
        await JSONResponse({"ok": True, "len": len(body)})(scope, receive, send)

    wrapped = pp.PhoneBodyLimitMiddleware(spy_app)

    async def run_chunked(chunks):
        scope = {"type": "http", "method": "POST", "path": "/phone/v1/settings/emotion", "headers": []}
        idx = {"i": 0}
        out = {"status": 0, "body": b""}

        async def recv():
            i = idx["i"]
            idx["i"] += 1
            if i < len(chunks):
                return {"type": "http.request", "body": chunks[i], "more_body": i + 1 < len(chunks)}
            return {"type": "http.disconnect"}

        async def snd(m):
            if m["type"] == "http.response.start":
                out["status"] = m["status"]
            elif m["type"] == "http.response.body":
                out["body"] += m.get("body", b"")

        await wrapped(scope, recv, snd)
        return out["status"], json.loads(out["body"].decode())

    st_ch_big, r_ch_big = asyncio.run(run_chunked([b"a" * 40000, b"b" * 30000]))
    ok(st_ch_big == 413 and r_ch_big["code"] == "too_large" and called["n"] == 0,
       "chunked >64 KB without Content-Length returns 413 too_large before handler runs")
    st_ch_exact, r_ch_exact = asyncio.run(run_chunked([b"a" * 32768, b"b" * 32768]))
    ok(st_ch_exact == 200 and r_ch_exact["len"] == 65536 and called["n"] == 1,
       "exact 64 KB (65536 bytes) passes through to handler with intact body")

    # Exception: turn/image accepts >64 KB JPEG (up to 4 MB), rejects >4 MB
    big_jpeg_new = b"\xff\xd8\xff\xe0" + b"N" * 100_000
    st_in, r_in = http(BASE, "/phone/v1/turn/image?message_id=pp-big-new&at=%d" % now_ms, APP,
                       method="POST", raw=big_jpeg_new, content_type="image/jpeg")
    ok(st_in == 200 and r_in.get("ok") is True and r_in.get("kept") is True,
       "POST /phone/v1/turn/image accepts 100 KB JPEG (>64 KB)")
    st_huge, r_huge = http(BASE, "/phone/v1/turn/image?message_id=pp-huge", APP,
                           method="POST", raw=b"\xff\xd8\xff\xe0" + b"X" * memory.IMAGE_MAX,
                           content_type="image/jpeg")
    assert_err_shape(st_huge, r_huge, "POST /phone/v1/turn/image over 4 MB", expect_status=413)

    # =========================================================================
    print("7. Whole-door MCP guard: nothing under /phone/ is ever an MCP tool")
    # =========================================================================
    async def list_mcp_tools():
        async with Client(BASE + "/rivia/v1/mcp", auth=APP) as c_app:
            app_t = {t.name: (t.description or "") for t in await c_app.list_tools()}
        async with Client(BASE + "/hub/v1/mcp", auth=ADMIN) as c_hub:
            hub_t = {t.name: (t.description or "") for t in await c_hub.list_tools()}
        return app_t, hub_t

    app_tools, hub_tools = asyncio.run(list_mcp_tools())
    all_mcp_names = set(app_tools) | set(hub_tools)

    ok(set(app_tools) == {
        "check_myself", "my_tools", "my_recent_tool_use", "my_skills", "read_skill",
        "check_my_plan", "search_rules", "suggest_rule", "suggest_goal", "request_blueprint", "my_blueprints",
        "request_agent_job", "my_agent_jobs",
        "my_routine_notes", "my_mail_rules", "set_mail_rule", "my_talk_queue", "checkin_evidence", "my_triggers", "suggest_trigger", "add_trigger", "my_followups", "track_promise", "close_followup", "my_activity", "hand_off", "my_handoffs", "my_notebooks", "search_notebook", "add_note", "my_plugins", "plugin_parts", "my_plugin_drafts", "change_plugin_draft",
        "hand_off", "my_handoffs", "my_projects", "my_notebooks", "search_notebook", "add_note", "my_plugins", "plugin_parts", "my_plugin_drafts", "change_plugin_draft",
    }, "/rivia/v1/mcp lists only its expected MCP tools: %s" % sorted(app_tools))
    ok(set(hub_tools) == {"status", "doors", "calls", "restart"},
       "/hub/v1/mcp lists only its expected MCP tools: %s" % sorted(hub_tools))

    phone_segments = set()
    for p in expected_ping_routes:
        tail = p[len("/phone/v1/"):]
        phone_segments.add(tail.replace("/", "_"))
        for part in tail.split("/"):
            if part not in ("turn", "screens", "settings"):
                phone_segments.add(part)
    phone_hits = [
        n for n in all_mcp_names
        if any(
            seg in n.lower()
            and not (seg in ("skill", "kill") and n in ("my_skills", "read_skill"))
            and not (seg == "blueprints" and n == "my_blueprints")
            and not (seg in ("agent_jobs", "jobs") and n == "my_agent_jobs")
            and not (seg == "talk" and n == "my_talk_queue")
            and not (seg == "triggers" and n == "my_triggers")
            and not (seg == "followups" and n == "my_followups")
            and not (seg == "activity" and n == "my_activity")
            and not (seg in ("health", "projects", "plugins", "research", "notebooks", "import", "email")
                     and n in ("my_health", "my_projects", "my_plugins", "my_research", "my_notebooks"))
            for seg in phone_segments
        )
        or "phone" in n.lower()
    ]
    ok(not phone_hits, "no MCP tool on /rivia/v1/mcp or /hub/v1/mcp matches any /phone/ route: %s" % phone_hits)
    ok(not [a for a in tools.ACTIONS if "phone" in a or a.startswith("route.")],
       "rivia_tools.ACTIONS contains no phone routes")

    code = _paths.code_files()  # raises if it finds fewer than 50 files
    phone_modules = sorted(
        os.path.basename(p)[:-3] for p in code
        if p.endswith("_app.py") and os.path.basename(p).startswith("rivia_")
    ) + ["rivia_applogin", "rivia_phone_paths"]
    ok(len(phone_modules) > 2, "found the phone route modules to check (%d)" % len(phone_modules))

    def ast_imports_and_calls(mod_name):
        tr = ast.parse(open(_paths.src(mod_name + ".py"), encoding="utf-8").read())
        mods = set()
        for n in ast.walk(tr):
            if isinstance(n, ast.Import):
                mods |= {a.name for a in n.names}
            elif isinstance(n, ast.ImportFrom) and n.module:
                mods.add(n.module)
        calls = {n.func.attr for n in ast.walk(tr) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
        return mods, calls

    for pm in phone_modules:
        mods, calls = ast_imports_and_calls(pm)
        ok("tool" not in calls and not {m for m in mods if m.startswith(("fastmcp", "mcp", "rivia_tools"))},
           "%s registers no MCP tool and imports no MCP/tool module" % pm)

    mcp_modules = ("rivia_tools", "rivia_admin", "rivia_battery", "rivia_registry")
    for mm in mcp_modules:
        mods, _ = ast_imports_and_calls(mm)
        leaked = mods & set(phone_modules)
        if mm == "rivia_admin":
            leaked -= {"rivia_ping_app"}
        ok(not leaked, "MCP module %s imports no phone route module (%s)" % (mm, sorted(leaked)))

    # Final check: nothing ever wrote old-paths.log
    ok(not os.path.exists(OLD_PATHS_LOG) and not os.path.exists(OLD_PATHS_LOG + ".1"),
       "still no old-paths.log written anywhere during the entire test run")

finally:
    server.should_exit = True

print("\n%d checks passed" % COUNT["n"])
