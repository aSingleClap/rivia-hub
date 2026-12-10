"""Refactor piece 7, PR A: phone routes regrouped into turn/, screens/ and settings/
(old paths kept as aliases + logged to <RIVIA_DIR>/logs/old-paths.log).

Checks:
  1. ROUTE_MAP covers every old (path, method) except emotion/line and memory/context;
     one handler per job; ping's routes include both old and new paths
  2. Every ROUTE_MAP entry answers on its new path with the same result as the old path
     for the same request (all 27 entries), using the existing route tests' fixtures
  3. Every old path (including emotion/line and memory/context) writes exactly one line
     to old-paths.log (no query string, headers or token); new paths and stay paths
     (login, ping, turn/context) write no log line; 5 MB rotation and never-raise
  4. Wrong methods on every new path get 405 with uniform JSON error shape
  5. Uniform failure reply shape {"ok": false, "code": ..., "error": ...} on every
     /phone/v1/ route's errors (400, 403, 404, 405, 413, 415, 429)
  6. 413 {"ok": false, "code": "too_large", "error": ...} over 64 KB before handler runs,
     except turn/image and old memory/image (which keep the 4 MB photo limit)
  7. Whole-door guard: nothing under /phone/ is ever an MCP tool on /rivia/v1/mcp or
     /hub/v1/mcp, and no phone module touches MCP or rivia_tools

Throwaway temp dirs and secrets; never touches ~/rivia, ~/.rivia or live code.
    python test_phone_paths.py
"""
import ast
import asyncio
import json
import os
import re
import secrets
import socket
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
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
    HOME=TMP,
    RIVIA_ISSUER="https://mcp.rivia.observer",
    RIVIA_JWT_KEY=secrets.token_hex(32),
    RIVIA_SIGNIN_CHECK="0",
    RIVIA_GOOGLE_TOKEN_PATH=os.path.join(DOT, "google_token.json"),
    RIVIA_NRC_LEXICON=os.path.join(TMP, "none.txt"),
    RIVIA_BODY_COLLECTOR="0",
    RIVIA_DREAM="0",
)
for _k in ("RIVIA_TRUST_KILL", "RIVIA_MEMORY_LOG", "GEMINI_API_KEY", "RIVIA_LOGIN_EMAIL"):
    os.environ.pop(_k, None)
sys.path.insert(0, HERE)

import uvicorn  # noqa: E402
from fastmcp import Client  # noqa: E402
from starlette.responses import JSONResponse  # noqa: E402

import rivia_applogin as al  # noqa: E402
import rivia_appraisal_app as aapp  # noqa: E402
import rivia_appraisal_settings as aset  # noqa: E402
import rivia_auth as ra  # noqa: E402
import rivia_emotion as emo  # noqa: E402
import rivia_emotion_app as eapp  # noqa: E402
import rivia_memory as memory  # noqa: E402
import rivia_memory_app as mapp  # noqa: E402
import rivia_normal as normal  # noqa: E402
import rivia_phone_paths as pp  # noqa: E402
import rivia_ping_app as ping_app  # noqa: E402
import rivia_progress_app as papp  # noqa: E402
import rivia_progress_settings as pset  # noqa: E402
import rivia_reading as rd  # noqa: E402
import rivia_reading_app as rapp  # noqa: E402
import rivia_reading_settings as rset  # noqa: E402
import rivia_server as rs  # noqa: E402
import rivia_style as st_mod  # noqa: E402
import rivia_style_app as sapp  # noqa: E402
import rivia_style_settings as sset  # noqa: E402
import rivia_time as rtime  # noqa: E402
import rivia_toggles as toggles  # noqa: E402
import rivia_toggles_app as tgapp  # noqa: E402
import rivia_tools as tools  # noqa: E402
import rivia_trust_app as tapp  # noqa: E402
import rivia_trust_settings as tset  # noqa: E402
import rivia_turn_app as turn_app  # noqa: E402

# Freeze emotion clock and stub external hooks (same fixtures as existing route tests)
_STOPPED = rtime.now_s()
rtime.now_s = lambda: _STOPPED
st_mod.her_state = lambda: {"name": "neutral", "intensity": "neutral", "a": 0.0, "rest_a": 0.0, "irritation": 0.0}
rd.CALENDAR = lambda a, b: []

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


def read_log_lines():
    p = pp.old_paths_log_path()
    if not os.path.exists(p):
        return []
    with open(p, encoding="utf-8") as f:
        return f.read().splitlines()


def clear_log():
    p = pp.old_paths_log_path()
    for path in (p, p + ".1"):
        if os.path.exists(path):
            os.remove(path)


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


LOG_LINE_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2} old-path [A-Z]+ (/phone/v1/\S+) (\d+|-)$"
)


def assert_one_old_log(before_count, method, old_path, status, forbidden=()):
    lines = read_log_lines()
    added = lines[before_count:]
    ok(len(added) == 1, "%s %s wrote exactly 1 old-paths.log line (got %d)" % (method, old_path, len(added)))
    line = added[0]
    m = LOG_LINE_RE.match(line)
    parts = line.split()
    ok(m is not None and parts[2] == method and parts[3] == old_path and parts[4] == str(status),
       "old-paths.log format matches: %r" % line)
    for secret in forbidden:
        ok(secret not in line, "old-paths.log leaks nothing sensitive (%r)" % secret)


def strip_volatile(obj):
    """Strip sub-second clock fields that differ between two sequential reads."""
    if isinstance(obj, dict):
        return {k: strip_volatile(v) for k, v in obj.items() if k not in ("rpd_resets_at", "at", "updated_at")}
    if isinstance(obj, list):
        return [strip_volatile(x) for x in obj]
    return obj


tools.reset_install()
server, BASE = serve(rs.public_app())
APP = ra.mint_door_token("app", 1)["token"]
ADMIN = ra.mint_door_token("admin", 1)["token"]

try:
    # =========================================================================
    print("1. ROUTE_MAP coverage, structure, single handler per job, and ping routes")
    # =========================================================================
    raw_old_routes = (
        ping_app.routes() + turn_app.routes() + eapp.routes() + papp.routes() + tapp.routes()
        + sapp.routes() + aapp.routes() + tgapp.routes() + mapp.routes() + rapp.routes()
    )
    old_route_paths = {r.path for r in raw_old_routes}

    # Probe every existing non-stay, non-retired old path with GET/POST/PUT/PATCH/DELETE to discover
    # every real (old_path, method) accepted by the existing handlers.
    discovered = set()
    for p in sorted(old_route_paths - pp.STAY_PATHS):
        for method in ("GET", "POST", "PUT", "PATCH", "DELETE"):
            # Send empty body (not JSON) for non-GET so valid handlers return 400 (not 405),
            # while unsupported methods return 405.
            st, _ = http(BASE, p, APP, method=method, raw=(b"" if method != "GET" else None))
            if st != 405:
                discovered.add((p, method))

    expected_in_map = {k for k in discovered if k[0] not in pp.RETIRED_OLD_PATHS}
    ok(set(pp.ROUTE_MAP.keys()) == expected_in_map,
       "ROUTE_MAP covers every old (path, method) except emotion/line and memory/context (%d entries)"
       % len(pp.ROUTE_MAP))
    ok(all(old not in pp.RETIRED_OLD_PATHS for old, _ in pp.ROUTE_MAP),
       "emotion/line and memory/context have no new path in ROUTE_MAP")
    ok(("/phone/v1/emotion/line", "GET") in discovered and ("/phone/v1/memory/context", "GET") in discovered,
       "retired old paths emotion/line and memory/context still answer GET")

    # Verify grouping prefixes & methods in ROUTE_MAP
    for (old_p, method), new_p in pp.ROUTE_MAP.items():
        if new_p.startswith("/phone/v1/screens/"):
            ok(method == "GET", "screens route is GET only: %s -> %s" % (old_p, new_p))
        elif new_p.startswith("/phone/v1/settings/"):
            ok(method == "POST", "settings route is POST only: %s -> %s" % (old_p, new_p))
        elif new_p.startswith("/phone/v1/turn/"):
            ok(method == "POST", "mapped turn route is POST only: %s -> %s" % (old_p, new_p))
        else:
            ok(False, "unexpected group for %s -> %s" % (old_p, new_p))

    # Verify one handler per job: each new path route wraps the exact same endpoint closure as its old path
    all_routes = rs.phone_routes()
    route_by_path = {r.path: r for r in all_routes}
    same_handler = []
    for new_p, (old_p, _methods) in pp.methods_for_new_paths().items():
        old_ep = route_by_path[old_p].endpoint
        new_ep = route_by_path[new_p].endpoint
        closure_vals = [c.cell_contents for c in (new_ep.__closure__ or ())]
        same_handler.append(old_ep in closure_vals)
    ok(all(same_handler) and len(same_handler) == len(pp.NEW_PATHS),
       "every new path (%d) points directly at its old path's handler (no copies of logic)" % len(same_handler))

    # ping lists both old and new paths (plus login, ping, turn/context)
    st_p, r_p = http(BASE, "/phone/v1/ping", APP)
    expected_ping_routes = sorted(old_route_paths | pp.NEW_PATHS | {ra.LOGIN_PATH})
    ok(st_p == 200 and r_p["routes"] == expected_ping_routes,
       "ping lists every old, new, and stay /phone/v1/ route (%d total)" % len(expected_ping_routes))

    # =========================================================================
    print("2. Every ROUTE_MAP entry answers identically on new vs old path + old-paths.log")
    # =========================================================================
    # Enable Day Log (l9) so memory/image, memory/item, etc. work end-to-end
    toggles.set_switch("l9", True, door="app_button", note="enable for phone paths test")
    # Prime DBs with fixtures
    emo.write(0, 0, 0, cause="init", door="code")
    _c = normal.db_open()
    rd.prepare(_c)
    _c.execute(
        "insert into reading_patterns(situation, measure, direction, state, words, size, days_seen, found_at, "
        "updated_at) values(?,?,?,?,?,?,?,?,?)",
        ("after_shift", "words", "down", "proposed", "Pattern one.", -5, 12, 0, 0),
    )
    pid1 = _c.execute("select last_insert_rowid()").fetchone()[0]
    _c.execute(
        "insert into reading_patterns(situation, measure, direction, state, words, size, days_seen, found_at, "
        "updated_at) values(?,?,?,?,?,?,?,?,?)",
        ("before_shift", "words", "down", "proposed", "Pattern two.", -5, 12, 0, 0),
    )
    pid2 = _c.execute("select last_insert_rowid()").fetchone()[0]
    _c.close()

    _m = memory.memory_open()
    _now = time.time()
    _m.execute(
        "insert into memories(kind, text, confidence, status, created_at, updated_at) values (?,?,?,?,?,?)",
        ("fact", "Jordan likes coffee.", 0.9, "active", _now, _now),
    )
    mem_id_1 = _m.execute("select last_insert_rowid()").fetchone()[0]
    _m.execute(
        "insert into memories(kind, text, confidence, status, created_at, updated_at) values (?,?,?,?,?,?)",
        ("fact", "Jordan likes tea.", 0.9, "active", _now, _now),
    )
    mem_id_2 = _m.execute("select last_insert_rowid()").fetchone()[0]
    _m.execute(
        "insert into questions(text, why, priority, status, shown, created_at, expires_at) values (?,?,?,?,?,?,?)",
        ("Question one?", "curious", 1, "open", 0, _now, _now + 86400),
    )
    q_id_1 = _m.execute("select last_insert_rowid()").fetchone()[0]
    _m.execute(
        "insert into questions(text, why, priority, status, shown, created_at, expires_at) values (?,?,?,?,?,?,?)",
        ("Question two?", "curious", 1, "open", 0, _now, _now + 86400),
    )
    q_id_2 = _m.execute("select last_insert_rowid()").fetchone()[0]
    _m.close()

    tested_entries = set()
    clear_log()

    # 2a. All 10 GET entries (screens/*)
    for (old_p, method), new_p in sorted(pp.ROUTE_MAP.items()):
        if method != "GET":
            continue
        query = "?days=7&secret_q=do_not_log" if old_p.endswith("/usage") else "?secret_q=do_not_log"
        n0 = len(read_log_lines())
        st_old, r_old = http(BASE, old_p + query, APP)
        assert_one_old_log(n0, "GET", old_p, st_old, forbidden=("secret_q", "do_not_log", APP))

        n1 = len(read_log_lines())
        st_new, r_new = http(BASE, new_p + query, APP)
        ok(len(read_log_lines()) == n1, "GET %s wrote no old-paths.log line" % new_p)
        ok(st_old == 200 and st_new == 200 and strip_volatile(r_new) == strip_volatile(r_old),
           "GET %s matches GET %s" % (new_p, old_p))

        # HEAD also works on screens/* and writes no log line
        st_h, _ = http(BASE, new_p, APP, method="HEAD")
        ok(st_h == 200 and len(read_log_lines()) == n1, "HEAD %s -> 200, no log line" % new_p)
        tested_entries.add((old_p, "GET"))

    # 2b. All 17 POST entries (turn/* and settings/*)
    now_ms = int(time.time() * 1000)
    now_s = time.time()

    def check_post_pair(old_p, new_p, body_old, body_new=None, *, raw_old=None, raw_new=None,
                        query_old="", query_new="", content_type="application/json",
                        before_each=None, compare=None):
        if before_each:
            before_each()
        n0 = len(read_log_lines())
        st_o, r_o = http(BASE, old_p + query_old, APP, body=body_old, method="POST",
                         raw=raw_old, content_type=content_type)
        assert_one_old_log(n0, "POST", old_p, st_o, forbidden=("secret_q", APP))

        if before_each:
            before_each()
        n1 = len(read_log_lines())
        st_n, r_n = http(BASE, new_p + query_new, APP,
                         body=(body_old if body_new is None else body_new),
                         method="POST", raw=(raw_old if raw_new is None else raw_new),
                         content_type=content_type)
        ok(len(read_log_lines()) == n1, "POST %s wrote no old-paths.log line" % new_p)
        if compare is not None:
            ok(st_o == 200 and st_n == 200 and compare(r_o, r_n),
               "POST %s matches POST %s" % (new_p, old_p))
        else:
            ok(st_o == 200 and st_n == 200 and strip_volatile(r_n) == strip_volatile(r_o),
               "POST %s matches POST %s" % (new_p, old_p))
        tested_entries.add((old_p, "POST"))

    # turn/words
    check_post_pair(
        "/phone/v1/trust/words", "/phone/v1/turn/words",
        {"message_id": "pp-w-old", "text": "Thanks, that worked!"},
        {"message_id": "pp-w-new", "text": "Thanks, that worked!"},
        compare=lambda a, b: (
            a["ok"] is b["ok"] is True and a["counted"] == b["counted"] is True
            and a["heard"] == b["heard"]
            and a["saved"]["value"] == b["saved"]["value"]
            and a["saved"]["area"] == b["saved"]["area"]
        ),
    )

    # turn/reply
    check_post_pair(
        "/phone/v1/appraisal/reply", "/phone/v1/turn/reply",
        {"message_id": "pp-r-old", "text": "Short reply.", "at": now_ms, "tool_only": False},
        {"message_id": "pp-r-new", "text": "Short reply.", "at": now_ms, "tool_only": False},
    )

    # turn/image
    jpeg_old = b"\xff\xd8\xff\xe0" + b"old-photo-bytes" * 10
    jpeg_new = b"\xff\xd8\xff\xe0" + b"new-photo-bytes" * 10
    check_post_pair(
        "/phone/v1/memory/image", "/phone/v1/turn/image",
        None, None,
        raw_old=jpeg_old, raw_new=jpeg_new,
        query_old="?message_id=pp-img-old&at=%d&secret_q=1" % now_ms,
        query_new="?message_id=pp-img-new&at=%d" % now_ms,
        content_type="image/jpeg",
        compare=lambda a, b: (
            a["ok"] is b["ok"] is True and a["kept"] is b["kept"] is True
            and a["new"] is b["new"] is True and set(a) == set(b)
        ),
    )

    # turn/usage
    check_post_pair(
        "/phone/v1/progress/usage", "/phone/v1/turn/usage",
        {"calls": [{"id": "pp-u-old", "at": now_s - 2, "model": "gemini-3.8-flash", "in": 120, "out": 30, "kind": "rivia_text"}]},
        {"calls": [{"id": "pp-u-new", "at": now_s - 2, "model": "gemini-3.8-flash", "in": 120, "out": 30, "kind": "rivia_text"}]},
    )

    # settings/emotion
    check_post_pair(
        "/phone/v1/emotion", "/phone/v1/settings/emotion",
        {"nudge": {"dv": 0.25}, "note": "dial check"},
        before_each=lambda: emo.write(0, 0, 0, cause="reset", door="code"),
    )

    # settings/progress
    check_post_pair(
        "/phone/v1/progress", "/phone/v1/settings/progress",
        {"set": {"mood.caps.worried": 0.12}, "note": "pp"},
        before_each=lambda: pset.reset("all", door="app_button"),
        compare=lambda a, b: a["ok"] is b["ok"] is True and a["edited"] == b["edited"] and a["changed"] == b["changed"],
    )
    pset.reset("all", door="app_button")

    # settings/trust
    check_post_pair(
        "/phone/v1/trust", "/phone/v1/settings/trust",
        {"set": {"sat.half_life_days": 20}, "note": "pp"},
        before_each=lambda: tset.reset("all", door="app_button"),
        compare=lambda a, b: a["ok"] is b["ok"] is True and a["edited"] == b["edited"] and a["changed"] == b["changed"],
    )
    tset.reset("all", door="app_button")

    # settings/trust/feedback
    check_post_pair(
        "/phone/v1/trust/feedback", "/phone/v1/settings/trust/feedback",
        {"value": 1, "message_id": "pp-fb-old", "text": "good answer"},
        {"value": 1, "message_id": "pp-fb-new", "text": "good answer"},
        compare=lambda a, b: (
            a["ok"] is b["ok"] is True
            and a["saved"]["value"] == b["saved"]["value"] == 1.0
            and a["saved"]["area"] == b["saved"]["area"]
        ),
    )

    # settings/trust/skill
    check_post_pair(
        "/phone/v1/trust/skill", "/phone/v1/settings/trust/skill",
        {"skill": "tool:get_tablet_battery", "mode": 1, "note": "pp"},
    )

    # settings/trust/kill
    check_post_pair(
        "/phone/v1/trust/kill", "/phone/v1/settings/trust/kill",
        {"kill": True, "note": "pp"},
        compare=lambda a, b: a["ok"] is b["ok"] is True and a["kill"]["killed"] is b["kill"]["killed"] is True,
    )
    http(BASE, "/phone/v1/settings/trust/kill", APP, {"kill": False})

    # settings/style
    check_post_pair(
        "/phone/v1/style", "/phone/v1/settings/style",
        {"set": {"banter.on": 1}, "note": "pp"},
        before_each=lambda: sset.reset("all", door="app_button"),
        compare=lambda a, b: a["ok"] is b["ok"] is True and a["edited"] == b["edited"] and a["changed"] == b["changed"],
    )
    sset.reset("all", door="app_button")

    # settings/appraisal
    check_post_pair(
        "/phone/v1/appraisal", "/phone/v1/settings/appraisal",
        {"set": {"limit.per_message": 0.2}, "note": "pp"},
        before_each=lambda: aset.reset("all", door="app_button"),
        compare=lambda a, b: a["ok"] is b["ok"] is True and a["edited"] == b["edited"] and a["changed"] == b["changed"],
    )
    aset.reset("all", door="app_button")

    # settings/toggles
    check_post_pair(
        "/phone/v1/toggles", "/phone/v1/settings/toggles",
        {"id": "l8", "on": False, "note": "pp"},
        before_each=lambda: toggles.set_switch("l8", True, door="app_button"),
    )
    toggles.set_switch("l8", True, door="app_button")

    # settings/memory/item
    check_post_pair(
        "/phone/v1/memory/item", "/phone/v1/settings/memory/item",
        {"id": mem_id_1, "action": "edit", "text": "Jordan loves coffee."},
        {"id": mem_id_2, "action": "edit", "text": "Jordan loves tea."},
        compare=lambda a, b: (
            a["ok"] is b["ok"] is True and a["action"] == b["action"] == "edit"
            and a["id"] == mem_id_1 and b["id"] == mem_id_2
        ),
    )

    # settings/memory/question
    check_post_pair(
        "/phone/v1/memory/question", "/phone/v1/settings/memory/question",
        {"id": q_id_1, "action": "drop"},
        {"id": q_id_2, "action": "drop"},
    )

    # settings/reading
    check_post_pair(
        "/phone/v1/reading", "/phone/v1/settings/reading",
        {"set": {"ask.per_day": 1}, "note": "pp"},
        before_each=lambda: rset.reset("all", door="app_button"),
        compare=lambda a, b: a["ok"] is b["ok"] is True and a["edited"] == b["edited"] and a["changed"] == b["changed"],
    )
    rset.reset("all", door="app_button")

    # settings/reading/pattern
    check_post_pair(
        "/phone/v1/reading/pattern", "/phone/v1/settings/reading/pattern",
        {"id": pid1, "confirm": True, "note": "pp"},
        {"id": pid2, "confirm": True, "note": "pp"},
        compare=lambda a, b: (
            a["ok"] is b["ok"] is True
            and a["pattern"]["state"] == b["pattern"]["state"] == "confirmed"
            and a["note"] == b["note"]
        ),
    )

    ok(tested_entries == set(pp.ROUTE_MAP.keys()),
       "every single ROUTE_MAP entry (%d/%d) was tested on old and new paths"
       % (len(tested_entries), len(pp.ROUTE_MAP)))

    # =========================================================================
    print("3. Retired old paths log; stay paths do not; 5 MB rotation and never-raise")
    # =========================================================================
    for retired in sorted(pp.RETIRED_OLD_PATHS):
        n0 = len(read_log_lines())
        st, r = http(BASE, retired + "?secret_tok=xyz", APP)
        ok(st == 200 and r.get("ok") is True, "GET %s still answers 200" % retired)
        assert_one_old_log(n0, "GET", retired, 200, forbidden=("secret_tok", "xyz", APP))

    # Stay paths write zero lines to old-paths.log
    n_stay = len(read_log_lines())
    ok(http(BASE, "/phone/v1/ping", APP)[0] == 200, "GET /phone/v1/ping -> 200")
    ok(http(BASE, "/phone/v1/turn/context", APP)[0] == 200, "GET /phone/v1/turn/context -> 200")
    al.reset_rate_limit()
    ok(http(BASE, "/phone/v1/login", None, body={"server_auth_code": "short"}, method="POST")[0] == 400,
       "POST /phone/v1/login -> 400 on short code")
    ok(len(read_log_lines()) == n_stay, "stay paths (ping, turn/context, login) wrote zero old-paths.log lines")

    # 5 MB rotation check (lower threshold temporarily so test stays fast and tiny)
    clear_log()
    orig_max = pp.OLD_PATHS_LOG_MAX
    try:
        pp.OLD_PATHS_LOG_MAX = 80
        ok(http(BASE, "/phone/v1/emotion", APP)[0] == 200, "first old-path call seeds log")
        ok(http(BASE, "/phone/v1/emotion", APP)[0] == 200, "second old-path call grows log past threshold")
        ok(http(BASE, "/phone/v1/emotion", APP)[0] == 200, "third old-path call rotates log")
        log_p = pp.old_paths_log_path()
        ok(os.path.exists(log_p + ".1") and os.path.exists(log_p),
           "old-paths.log rotates to old-paths.log.1 once over max size")
        ok(len(read_log_lines()) == 1, "fresh old-paths.log holds the post-rotation line")
    finally:
        pp.OLD_PATHS_LOG_MAX = orig_max

    # Never-raise check: even if RIVIA_DIR points under an unwritable regular file, old path still answers 200
    blocker = os.path.join(TMP, "not_a_dir")
    with open(blocker, "w") as f:
        f.write("block")
    orig_rivia_dir = os.environ["RIVIA_DIR"]
    try:
        os.environ["RIVIA_DIR"] = blocker
        st_b, r_b = http(BASE, "/phone/v1/toggles", APP)
        ok(st_b == 200 and r_b.get("ok") is True,
           "unwritable old-paths.log never raises and never changes the reply")
    finally:
        os.environ["RIVIA_DIR"] = orig_rivia_dir

    # =========================================================================
    print("4. Wrong methods on every new path get 405 (uniform JSON error, no log line)")
    # =========================================================================
    clear_log()
    for new_p, (_old_p, allowed) in sorted(pp.methods_for_new_paths().items()):
        allowed_set = set(allowed) | ({"HEAD"} if "GET" in allowed else set())
        wrong = [m for m in ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS") if m not in allowed_set]
        for m in wrong:
            raw = b"{}" if m in ("POST", "PUT", "PATCH") else None
            st, r = http(BASE, new_p, APP, method=m, raw=raw)
            if m == "HEAD":
                ok(st == 405, "HEAD %s -> 405" % new_p)
            else:
                assert_err_shape(st, r, "%s %s" % (m, new_p), expect_status=405, expect_code="method_not_allowed")
    ok(read_log_lines() == [], "wrong-method calls on new paths write zero old-paths.log lines")

    # =========================================================================
    print("5. Uniform failure reply shape on every /phone/v1/ route")
    # =========================================================================
    # 403 wrong_door (admin token) on /phone/v1/
    for p in ("/phone/v1/screens/emotion", "/phone/v1/settings/emotion", "/phone/v1/turn/words",
              "/phone/v1/ping", "/phone/v1/turn/context", "/phone/v1/emotion"):
        st, r = http(BASE, p, ADMIN)
        assert_err_shape(st, r, "ADMIN on %s" % p, expect_status=403, expect_code="wrong_door")
        ok(r.get("error_description") == "this token isn't for this path",
           "403 wrong_door keeps error_description on %s" % p)

    # /phone/v1/login errors (400, 405 with app token, 503 not_configured, 429 rate_limited)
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

    # Bad input / bad JSON errors on every POST route (new paths) + GET error cases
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
        ("GET", "/phone/v1/screens/progress/usage?days=abc", None, None, 400),
        ("POST", "/phone/v1/ping", {}, None, 405),
        ("POST", "/phone/v1/turn/context", {}, None, 405),
    ]
    for method, path, body, raw, want_st in error_probes:
        st, r = http(BASE, path, APP, body=body, method=method, raw=raw)
        assert_err_shape(st, r, "%s %s error" % (method, path), expect_status=want_st)

    # =========================================================================
    print("6. 64 KB body limit (413 too_large before handler runs), except photo route")
    # =========================================================================
    over_64k = b"x" * (pp.MAX_BODY_BYTES + 1)
    for method, path, tok in (
        ("POST", "/phone/v1/settings/emotion", APP),
        ("POST", "/phone/v1/emotion", APP),
        ("POST", "/phone/v1/turn/words", APP),
        ("POST", "/phone/v1/trust/words", APP),
        ("POST", "/phone/v1/turn/reply", APP),
        ("POST", "/phone/v1/turn/usage", APP),
        ("POST", "/phone/v1/progress/usage", APP),
        ("POST", "/phone/v1/settings/toggles", APP),
        ("POST", "/phone/v1/settings/memory/item", APP),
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

    # Exception: turn/image and memory/image accept >64 KB JPEG (up to 4 MB), reject >4 MB
    big_jpeg_new = b"\xff\xd8\xff\xe0" + b"N" * 100_000
    big_jpeg_old = b"\xff\xd8\xff\xe0" + b"O" * 100_000
    st_in, r_in = http(BASE, "/phone/v1/turn/image?message_id=pp-big-new&at=%d" % now_ms, APP,
                       method="POST", raw=big_jpeg_new, content_type="image/jpeg")
    ok(st_in == 200 and r_in.get("ok") is True and r_in.get("kept") is True,
       "POST /phone/v1/turn/image accepts 100 KB JPEG (>64 KB)")
    st_io, r_io = http(BASE, "/phone/v1/memory/image?message_id=pp-big-old&at=%d" % now_ms, APP,
                       method="POST", raw=big_jpeg_old, content_type="image/jpeg")
    ok(st_io == 200 and r_io.get("ok") is True and r_io.get("kept") is True,
       "POST /phone/v1/memory/image accepts 100 KB JPEG (>64 KB)")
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

    # Exact MCP tool sets on both doors — neither includes any phone route
    ok(set(app_tools) == {"get_tablet_battery", "hub_status", "list_tools", "list_calls", "health_status"},
       "/rivia/v1/mcp lists only its expected MCP tools: %s" % sorted(app_tools))
    ok(set(hub_tools) == {"status", "doors", "calls", "restart"},
       "/hub/v1/mcp lists only its expected MCP tools: %s" % sorted(hub_tools))

    # No /phone/ path or route keyword appears as any MCP tool name on either door
    phone_segments = set()
    for p in expected_ping_routes:
        tail = p[len("/phone/v1/"):]
        phone_segments.add(tail.replace("/", "_"))
        for part in tail.split("/"):
            if part not in ("turn", "screens", "settings"):
                phone_segments.add(part)
    phone_hits = [n for n in all_mcp_names if any(seg in n.lower() for seg in phone_segments) or "phone" in n.lower()]
    ok(not phone_hits, "no MCP tool on /rivia/v1/mcp or /hub/v1/mcp matches any /phone/ route: %s" % phone_hits)
    ok(not [a for a in tools.ACTIONS if "phone" in a or a.startswith("route.")],
       "rivia_tools.ACTIONS contains no phone routes")

    # Static AST check across ALL phone route modules and ALL MCP tool-registering modules
    phone_modules = sorted(
        f[:-3] for f in os.listdir(HERE)
        if f.endswith("_app.py") and f.startswith("rivia_")
    ) + ["rivia_applogin", "rivia_phone_paths"]

    def ast_imports_and_calls(mod_name):
        tr = ast.parse(open(os.path.join(HERE, mod_name + ".py"), encoding="utf-8").read())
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

    mcp_modules = ("rivia_tools", "rivia_admin", "rivia_battery", "rivia_health_tool")
    for mm in mcp_modules:
        mods, _ = ast_imports_and_calls(mm)
        leaked = mods & set(phone_modules)
        # Piece 8: the hub's status tool reads the installed commit through rivia_ping_app.read_commit() (read-only;
        # an in-function import, no route and no tool of the phone door).
        if mm == "rivia_admin":
            leaked -= {"rivia_ping_app"}
        ok(not leaked, "MCP module %s imports no phone route module (%s)" % (mm, sorted(leaked)))

finally:
    server.should_exit = True

print("\n%d checks passed" % COUNT["n"])
