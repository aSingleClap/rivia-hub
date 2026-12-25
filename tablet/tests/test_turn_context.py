"""Refactor piece 6 (tablet): GET /phone/v1/turn/context (one call before each reply).
Checks:
  1. For the same message, /phone/v1/turn/context's fields equal what rivia_emotion_app.line_after and
     rivia_memory_app.context_after answer (both with ?after=<id> and without ?after), and mood is never mutated.
  2. line_wait.wait_for runs once per call, memory.log_line runs once per call, and both halves run in parallel.
  3. Partial failure isolation: memory half failing alone still answers 200 with the line; line half failing alone
     still answers 200 with memory; both failing answers 500.
  4. preview=1 doesn't record (last_used, question shown, question_shown_at unchanged), while normal call records.
  5. Switches: l3 off gives caution ""; l9.recall off gives memory matching the old /memory/context route.
  6. Auth, methods, call log, ping route list, and never an MCP tool on /rivia/v1/mcp or /hub/v1/mcp.
  7. A reading pattern he confirmed (7.8): one short line, only in that situation; nothing for a guess, a rejected one,
     a private chat, or with 7.8 or Layer 7 off.
Runs against throwaway RIVIA_DIR / temp dirs; never touches ~/rivia or live code.
    python test_turn_context.py
"""
import ast
import asyncio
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

import uvicorn  # noqa: E402
from fastmcp import Client  # noqa: E402

import rivia_appraisal as ap  # noqa: E402
import rivia_auth as ra  # noqa: E402
import rivia_emotion as emo  # noqa: E402
import rivia_emotion_app as eapp  # noqa: E402
import rivia_line_wait as line_wait  # noqa: E402
import rivia_memory as memory  # noqa: E402
import rivia_memory_app as mapp  # noqa: E402
import rivia_server as rs  # noqa: E402
import rivia_store as store  # noqa: E402
import rivia_style as style_mod  # noqa: E402
import rivia_time as _rt  # noqa: E402
import rivia_toggles as toggles  # noqa: E402
import rivia_tools as tools  # noqa: E402
import rivia_turn_app as turn_app  # noqa: E402

# Freeze emotion decay clock so mood line comparisons across consecutive calls are exact.
_STOPPED = _rt.now_s()
_rt.now_s = lambda: _STOPPED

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


def http(base, path, token=None, body=None, method=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method or ("POST" if data is not None else "GET"))
    if token:
        req.add_header("authorization", "Bearer " + token)
    if data is not None:
        req.add_header("content-type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode()
            status = resp.status
    except urllib.error.HTTPError as e:
        raw = e.read().decode()
        status = e.code
    try:
        return status, json.loads(raw)
    except ValueError:
        return status, raw


APP = ra.mint_door_token("app", 1)["token"]
ADMIN = ra.mint_door_token("admin", 1)["token"]

tools.reset_install()
server, BASE = serve(rs.public_app())

try:
    # Enable Day Log + Recall (l9 and l9.recall) and seed realistic state.
    toggles.set_switch("l9", True, door="app_button", note="enable day log for turn context test")

    # Seed non-neutral mood, style line, caution and memories/today events.
    emo.write(*(0.5 * x for x in emo.REFERENCE_POINTS["annoyance"]), cause="turn test", door="code")
    mood_before = emo.read()

    now_s = time.time()
    tcon = memory.today_open()
    try:
        memory.add_event(tcon, "message", "Earlier I checked the greenhouse watering timer.", at=now_s - 600,
                         message_id="m-earlier", now=now_s - 600)
        memory.add_event(tcon, "message", "Can you remind me about the greenhouse timer?", at=now_s - 5,
                         message_id="m-turn-1", now=now_s - 5)
    finally:
        tcon.close()

    mcon = memory.memory_open()
    try:
        mcon.execute("insert into memories(kind, text, about, confidence, created_at, updated_at) values "
                     "('fact', 'Jordan keeps a greenhouse timer in the shed.', 'greenhouse', 0.9, ?, ?)",
                     (now_s - 3600, now_s - 3600))
        mcon.execute("insert into memories(kind, text, about, confidence, created_at, updated_at) values "
                     "('person', 'Sam is Jordan''s cousin.', 'sam', 0.8, ?, ?)",
                     (now_s - 3600, now_s - 3600))
    finally:
        mcon.close()

    # Provide non-empty style & caution so equality checks cover every field.
    orig_style_for_line = style_mod.for_line
    orig_ap_for_answer = ap.for_answer
    style_mod.for_line = lambda con=None, now=None: "Keep it brief and steady."
    ap.for_answer = lambda con=None: "Caution (check before answering): verify the timer."

    # =========================================================================
    print("1. Auth, methods, ping route list, call log, and never an MCP tool")
    # =========================================================================
    ok(http(BASE, "/phone/v1/turn/context")[0] == 401, "no token -> 401")
    ok(http(BASE, "/phone/v1/turn/context", "bad.tok.val")[0] == 401, "bad token -> 401")
    ok(http(BASE, "/phone/v1/turn/context", ADMIN)[0] == 403, "admin token -> 403")
    ok(http(BASE, "/phone/v1/turn/context", APP, body={}, method="POST")[0] == 405, "POST -> 405")
    ok(all(http(BASE, "/phone/v1/turn/context", APP, method=m)[0] == 405 for m in ("PUT", "PATCH", "DELETE")),
       "PUT, PATCH, DELETE -> 405")
    ok(http(BASE, "/phone/v1/turn/context", APP, method="HEAD")[0] == 200, "HEAD -> 200")

    st_ping, ping_body = http(BASE, "/phone/v1/ping", APP)
    ok(st_ping == 200 and "/phone/v1/turn/context" in ping_body["routes"],
       "ping's routes include /phone/v1/turn/context")

    # Verify _logged_route(r, "app_turn", "route.turn") recorded in call log
    calls = tools.list_call_rows(limit=20)
    ok(any(r["door"] == "app" and r["tool"] == "app_turn" and r["action"] == "route.turn" and r["ok"] for r in calls),
       "turn/context logged as app_turn / route.turn")

    # Never an MCP tool on /rivia/v1/mcp or /hub/v1/mcp
    async def list_mcp():
        async with Client(BASE + "/rivia/v1/mcp", auth=APP) as c_app:
            a = {t.name for t in await c_app.list_tools()}
        async with Client(BASE + "/hub/v1/mcp", auth=ADMIN) as c_hub:
            h = {t.name for t in await c_hub.list_tools()}
        return a, h

    app_tools, hub_tools = asyncio.run(list_mcp())
    ok(not any("turn" in n or "context" in n for n in app_tools | hub_tools),
       "not an MCP tool on /rivia/v1/mcp or /hub/v1/mcp: app=%s hub=%s" % (sorted(app_tools), sorted(hub_tools)))

    # AST guard: rivia_turn_app imports no mcp/fastmcp/rivia_tools and never calls .tool()
    tree = ast.parse(open(_paths.src("rivia_turn_app.py")).read())
    mods = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            mods.add(node.module)
    attr_calls = {n.func.attr for n in ast.walk(tree)
                  if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
    ok("tool" not in attr_calls and not {m for m in mods if m.startswith(("fastmcp", "mcp", "rivia_tools"))},
       "rivia_turn_app registers no MCP tool and imports no tool module")

    # =========================================================================
    print("2. Equality with line_after and context_after (with ?after and without ?after)")
    # =========================================================================
    line_wait.mark_done("m-turn-1")
    # Sections 2 to 4 compare whole answers: they all get the same moment ("Right now: ... 3:45 PM" changes every minute).
    real_time, moment = time.time, time.time()
    time.time = lambda: moment

    st_t, r_turn = http(BASE, "/phone/v1/turn/context?after=m-turn-1", APP)
    r_line = asyncio.run(eapp.line_after("m-turn-1"))
    r_mem = asyncio.run(mapp.context_after("m-turn-1", record=True))

    ok(st_t == 200, "with ?after: turn/context returns 200")
    ok(set(r_turn) == {"ok", "line", "shadow", "style", "delivery", "caution", "permissions", "read", "waited_ms", "memory", "actions", "routine_notes_waiting", "talk", "approvals_waiting"},
       "with ?after: exact keys %r" % sorted(r_turn))
    ok(r_turn["talk"] == {"waiting": 0, "held": 0, "mode": "wait"}, "empty queue waits")
    ok(r_turn["actions"] == [] and r_turn["routine_notes_waiting"] == 0,
       "with ?after: actions is empty list and routine_notes_waiting is 0")
    ok(r_turn["ok"] is True and r_turn["line"].startswith("mood: ") and r_turn["style"] == "Keep it brief and steady."
       and r_turn["caution"] == "Caution (check before answering): verify the timer."
       and r_turn["read"] == "done" and isinstance(r_turn["waited_ms"], int),
       "with ?after: non-neutral mood line, style, caution, read=done, int waited_ms")
    for k in ("ok", "line", "shadow", "style", "caution", "permissions", "read"):
        ok(r_turn[k] == r_line[k], "with ?after: field %r matches line_after" % k)
    ok(r_turn["memory"] == r_mem and "greenhouse" in r_turn["memory"]["text"].lower(),
       "with ?after: memory object equals context_after exactly")

    # Without ?after: no waits, matches line_reply() + context_view(None)
    t0 = time.monotonic()
    st_tn, r_turn_no = http(BASE, "/phone/v1/turn/context", APP)
    took_no = time.monotonic() - t0
    r_line_no = asyncio.run(eapp.line_after(None))
    r_mem_no = asyncio.run(mapp.context_after(None, record=True))
    for _ in range(2):                      # a wait would show every time, a busy machine only now and then
        t0 = time.monotonic()
        http(BASE, "/phone/v1/turn/context?preview=1", APP)
        took_no = min(took_no, time.monotonic() - t0)

    ok(st_tn == 200 and took_no < 0.5,
       "without ?after: 200 and fast (%.2fs, no waits)" % took_no)
    ok(set(r_turn_no) == {"ok", "line", "shadow", "style", "delivery", "caution", "permissions", "memory", "actions", "routine_notes_waiting", "talk", "approvals_waiting"},
       "without ?after: exact keys (no read/waited_ms): %r" % sorted(r_turn_no))
    ok(r_turn_no["actions"] == [] and r_turn_no["routine_notes_waiting"] == 0,
       "without ?after: actions is empty list and routine_notes_waiting is 0")
    for k in ("ok", "line", "shadow", "style", "caution", "permissions"):
        ok(r_turn_no[k] == r_line_no[k], "without ?after: field %r matches line_after" % k)
    ok(r_turn_no["memory"] == r_mem_no, "without ?after: memory object equals context_after exactly")
    ok(emo.read() == mood_before, "turn/context only reads mood and never modifies it")

    # =========================================================================
    print("3. One Flash wait, one memory.log_line, and concurrent execution")
    # =========================================================================
    wait_calls = []
    log_calls = []
    orig_wait_for = line_wait.wait_for
    orig_log_line = memory.log_line
    orig_context_after = mapp.context_after

    ran = {}                                # when each half ran: (start, end)

    async def spy_wait_for(mid, timeout=None):
        wait_calls.append(mid)
        t0 = time.monotonic()
        await asyncio.sleep(0.35)
        ran["line"] = (t0, time.monotonic())
        return "done", 350

    def spy_log_line(after_id, mood, style, now=None, con=None):
        log_calls.append((after_id, mood, style))
        return orig_log_line(after_id, mood, style, now=now, con=con)

    async def slow_context_after(after=None, record=True, **kw):
        t0 = time.monotonic()
        await asyncio.sleep(0.35)
        ran["memory"] = (t0, time.monotonic())
        return await orig_context_after(after, record=record, **kw)

    line_wait.wait_for = spy_wait_for
    memory.log_line = spy_log_line
    mapp.context_after = slow_context_after
    try:
        st_c, r_c = http(BASE, "/phone/v1/turn/context?after=m-turn-1", APP)
    finally:
        line_wait.wait_for = orig_wait_for
        memory.log_line = orig_log_line
        mapp.context_after = orig_context_after

    ok(st_c == 200 and wait_calls == ["m-turn-1"],
       "line_wait.wait_for ran exactly once per turn/context call (%r)" % wait_calls)
    ok(len(log_calls) == 1 and log_calls[0][0] == "m-turn-1",
       "memory.log_line ran exactly once per turn/context call (%r)" % log_calls)
    ok(r_c["read"] == "done" and r_c["memory"].get("ok") is True and set(ran) == {"line", "memory"},
       "both halves waited and answered, neither failed quietly (%s, memory %r)" % (sorted(ran), r_c["memory"].get("code")))
    (a0, a1), (b0, b1) = ran.get("line", (0, 0)), ran.get("memory", (0, 0))
    both = min(a1, b1) - max(a0, b0)        # not the total time: that hangs on how fast the machine is right now
    ok(both > 0, "both halves ran at the same time (%.2fs of their 0.35s)" % both)

    # Without ?after: neither wait_for nor log_line runs
    wait_calls.clear()
    log_calls.clear()
    line_wait.wait_for = spy_wait_for
    memory.log_line = spy_log_line
    try:
        st_nw, _ = http(BASE, "/phone/v1/turn/context", APP)
    finally:
        line_wait.wait_for = orig_wait_for
        memory.log_line = orig_log_line
    ok(st_nw == 200 and wait_calls == [] and log_calls == [],
       "without ?after: wait_for and log_line do not run")

    # =========================================================================
    print("4. Partial failure isolation and 500 when both fail")
    # =========================================================================
    orig_line_after = eapp.line_after

    async def boom_mem(after=None, record=True, **kw):
        raise RuntimeError("memory db exploded")

    async def boom_line(after=None):
        raise RuntimeError("emotion db exploded")

    # 4a. Memory fails alone -> 200 with valid line + memory={"ok": False, "code": "internal"}
    mapp.context_after = boom_mem
    try:
        st_mf, r_mf = http(BASE, "/phone/v1/turn/context?after=m-turn-1", APP)
    finally:
        mapp.context_after = orig_context_after
    ok(st_mf == 200 and r_mf["ok"] is True and r_mf["line"] == r_line["line"]
       and r_mf["style"] == "Keep it brief and steady."
       and r_mf["caution"] == "Caution (check before answering): verify the timer."
       and r_mf["read"] == "done" and r_mf["memory"] == {"ok": False, "code": "internal"},
       "memory failing alone still returns 200 with line and memory error object: %r" % r_mf)

    # 4b. Line fails alone -> 200 with empty line/style/caution/permissions, read="error", valid memory
    eapp.line_after = boom_line
    try:
        st_lf, r_lf = http(BASE, "/phone/v1/turn/context?after=m-turn-1", APP)
        st_lfn, r_lfn = http(BASE, "/phone/v1/turn/context", APP)
    finally:
        eapp.line_after = orig_line_after
    ok(st_lf == 200 and r_lf["ok"] is True and r_lf["line"] == "" and r_lf["style"] == ""
       and r_lf["caution"] == "" and r_lf["permissions"] == "" and r_lf["read"] == "error"
       and r_lf["memory"] == r_mem,
       "line failing alone (with ?after) returns 200 with empty line fields, read='error' and real memory")
    ok(st_lfn == 200 and r_lfn["ok"] is True and r_lfn["line"] == "" and r_lfn["style"] == ""
       and r_lfn["caution"] == "" and r_lfn["permissions"] == "" and r_lfn["read"] == "error"
       and r_lfn["memory"] == r_mem_no,
       "line failing alone (without ?after) returns 200 with empty line fields, read='error' and real memory")

    # 4c. Both fail -> 500
    eapp.line_after = boom_line
    mapp.context_after = boom_mem
    try:
        st_both, r_both = http(BASE, "/phone/v1/turn/context?after=m-turn-1", APP)
    finally:
        eapp.line_after = orig_line_after
        mapp.context_after = orig_context_after
    ok(st_both == 500 and r_both["ok"] is False and r_both["code"] == "internal" and r_both["error"] == "RuntimeError; RuntimeError",
       "both halves failing returns 500: %r" % r_both)

    time.time = real_time

    # =========================================================================
    print("5. preview=1 doesn't record")
    # =========================================================================
    mcon = memory.memory_open()
    try:
        mcon.execute("update memories set last_used = null")
        mcon.execute("delete from questions")
        mcon.execute("delete from meta where key = 'question_shown_at'")
        mcon.execute("insert into questions(text, why, priority, shown, created_at, expires_at) values "
                     "('Did the greenhouse timer work?', 'check', 1, 0, ?, ?)",
                     (now_s - 60, now_s + 86400))
    finally:
        mcon.close()

    st_pv, r_pv = http(BASE, "/phone/v1/turn/context?after=m-turn-1&preview=1&mem_max=8000", APP)
    ok(st_pv == 200 and r_pv["memory"]["counts"]["question"] == 1
       and "Did the greenhouse timer work?" in r_pv["memory"]["text"],
       "preview=1 returns memory and queued question")

    mcon = memory.memory_open()
    try:
        last_used_pv = [r[0] for r in mcon.execute("select last_used from memories").fetchall()]
        shown_pv = mcon.execute("select shown from questions").fetchone()[0]
        q_at_pv = store.get_meta(mcon, "question_shown_at")
    finally:
        mcon.close()
    ok(all(v is None for v in last_used_pv) and shown_pv == 0 and q_at_pv is None,
       "preview=1 did not update last_used, questions.shown, or question_shown_at")

    # mem_max (Jordan, Dec 18: raise the app's memory limit): a newer app asks for up to 8000; older apps send nothing.
    import rivia_memory_app as _mapp
    _orig_after, _seen = _mapp.context_after, []

    async def _spy(after=None, record=True, limit=None):
        _seen.append(limit)
        return await _orig_after(after, record=record, limit=limit)
    _mapp.context_after = _spy
    try:
        for q_s in ("", "&mem_max=8000", "&mem_max=99999", "&mem_max=100", "&mem_max=abc"):
            http(BASE, "/phone/v1/turn/context?after=m-turn-1&preview=1" + q_s, APP)
    finally:
        _mapp.context_after = _orig_after
    ok(_seen == [None, 8000, 8000, 4000, None],
       "mem_max: none -> 4000 default, 8000 kept, clamped to 4000..8000, junk ignored (%s)" % (_seen,))

    # Now without preview=1: DOES record
    st_rec, r_rec = http(BASE, "/phone/v1/turn/context?after=m-turn-1&mem_max=8000", APP)
    mcon = memory.memory_open()
    try:
        last_used_rec = [r[0] for r in mcon.execute("select last_used from memories").fetchall()]
        shown_rec = mcon.execute("select shown from questions").fetchone()[0]
        q_at_rec = store.get_meta(mcon, "question_shown_at")
    finally:
        mcon.close()
    ok(st_rec == 200 and r_rec["memory"]["counts"]["question"] == 1
       and any(v is not None for v in last_used_rec) and shown_rec == 1 and q_at_rec is not None,
       "without preview=1: records last_used, increments question shown, sets question_shown_at")

    # =========================================================================
    print("6. Switches: l3 off -> caution ''; l9.recall off -> memory matches context_after")
    # =========================================================================
    toggles.set_switch("l3", False, door="app_button", note="test l3 off")
    try:
        st_l3, r_l3 = http(BASE, "/phone/v1/turn/context?after=m-turn-1", APP)
        r_l3o = asyncio.run(eapp.line_after("m-turn-1"))
        ok(st_l3 == 200 and r_l3["caution"] == "" and r_l3o["caution"] == "",
           "l3 off gives caution '' on both turn/context and line_after")
    finally:
        toggles.set_switch("l3", True, door="app_button", note="restore l3")

    toggles.set_switch("l9.recall", False, door="app_button", note="test recall off")
    try:
        st_ro, r_ro = http(BASE, "/phone/v1/turn/context?after=m-turn-1", APP)
        r_roo = asyncio.run(mapp.context_after("m-turn-1", record=True))
        ok(st_ro == 200 and r_ro["memory"] == r_roo
           and r_ro["memory"]["on"] is False and r_ro["memory"]["text"] == "",
           "l9.recall off gives memory matching context_after exactly: %r" % r_ro["memory"])
    finally:
        toggles.set_switch("l9.recall", True, door="app_button", note="restore recall")

    import rivia_speak as speak
    from unittest.mock import patch
    noon = 1797354000  # Dec 15, 2026 at noon in New York
    with patch.object(speak.routines, "NOW", return_value=noon):
        speak.routines.set_presence(live=False, audio_on=False, headphones=True, app_open=True)
        held = speak.enqueue("held", "reason", "goal", 1)
        speak.acknowledge("ignored", [held], now=noon - 1800)
        # Decision 48 (Dec 18): no retry. An ignored topic stays held (mode wait) through HEAD, preview and GET,
        # until Jordan asks or a fresh topic arrives.
        http(BASE, "/phone/v1/turn/context", APP, method="HEAD")
        st, body = http(BASE, "/phone/v1/turn/context?preview=1", APP)
        ok(st == 200 and body["talk"] == {"waiting": 0, "held": 1, "mode": "wait"}, "ignored topic stays held: preview")
        st, body = http(BASE, "/phone/v1/turn/context", APP)
        ok(st == 200 and body["talk"] == {"waiting": 0, "held": 1, "mode": "wait"}, "ignored topic stays held: GET")
        ok(speak._summary() == (0, 1), "GET never re-queues an ignored topic (no retry)")
        speak.enqueue("fresh", "reason", "goal", 2)
        st, body = http(BASE, "/phone/v1/turn/context", APP)
        ok(st == 200 and body["talk"] == {"waiting": 1, "held": 1, "mode": "speak"}, "a fresh topic may be spoken; the ignored one stays held")

    style_mod.for_line = orig_style_for_line
    ap.for_answer = orig_ap_for_answer

    # =========================================================================
    print("7. A pattern he confirmed: one line in her next reply's context, only then")
    # =========================================================================
    import rivia_normal as normal
    import rivia_reading as reading
    from datetime import datetime
    shift = {"title": "Work Shift: HMC", "all_day": False}   # a made-up shift that ended an hour ago
    for edge, back in (("start", 9), ("end", 1)):
        shift[edge] = datetime.fromtimestamp(time.time() - back * 3600, reading.NY).isoformat()
    orig_calendar, reading.CALENDAR = reading.CALENDAR, lambda a, b: [dict(shift)]
    FIT = "Shorter messages are normal for him right now, after a shift. Match that without mentioning it."

    def says(mid, private=False):
        """His typed message through the real routes; what her reply is then told about how to sound."""
        body = {"message_id": mid, "text": "plan work", "sent_at": int(time.time() * 1000), "chat_id": "c7"}
        http(BASE, "/phone/v1/turn/words", APP, dict(body, private=True) if private else body)
        st, r = http(BASE, "/phone/v1/turn/context?" + ("private=1" if private else "after=" + mid), APP)
        assert st == 200, (st, r)
        return r

    ok(FIT not in says("fit-0")["style"], "no pattern yet: nothing")
    bcon = normal.db_open()
    try:
        bcon.execute("insert into reading_patterns(situation, measure, direction, state, words, size, days_seen, "
                     "found_at, updated_at) values(?,?,?,?,?,?,?,?,?)",
                     ("after_shift", "words", "down", "proposed", "After HMC shifts you're writing shorter messages, "
                      "about 40% shorter than other times.", -5, 12, 0, 0))
        pid = bcon.execute("select id from reading_patterns").fetchone()[0]
    finally:
        bcon.close()
    ok(FIT not in says("fit-1")["style"], "only a guess: nothing")
    ok(http(BASE, "/phone/v1/settings/reading/pattern", APP, {"id": pid, "confirm": True})[0] == 200,
       "he taps That's right")
    got = says("fit-2")
    ok(got["read"] == "done" and got["style"].endswith(FIT) and got["style"].count("without mentioning it") == 1,
       "confirmed and happening now: %r" % got["style"])
    ok("40%" not in json.dumps(got) and "HMC" not in got["style"], "no numbers and no workplace in it")
    ok(emo.read() == mood_before, "her mood is exactly as before")
    priv = says("fit-3", private=True)
    ok(priv["private"] is True and priv["style"] == "" and FIT not in json.dumps(priv), "a private chat: nothing")
    for sw in ("l7.8", "l7"):
        toggles.set_switch(sw, False, door="app_button", note="test")
        ok(FIT not in says("fit-off-" + sw)["style"], "%s off: nothing" % sw)
        toggles.set_switch(sw, True, door="app_button", note="test")
    shift["end"] = datetime.fromtimestamp(time.time() + 3600, reading.NY).isoformat()   # still at work
    bcon = normal.db_open()
    try:
        bcon.execute("delete from reading_shifts")
    finally:
        bcon.close()
    ok(FIT not in says("fit-4")["style"], "another situation: nothing")
    http(BASE, "/phone/v1/settings/reading/pattern", APP, {"id": pid, "confirm": False})
    shift["end"] = datetime.fromtimestamp(time.time() - 3600, reading.NY).isoformat()
    bcon = normal.db_open()
    try:
        bcon.execute("delete from reading_shifts")
    finally:
        bcon.close()
    ok(FIT not in says("fit-5")["style"], "he changes his mind (That's wrong): nothing")
    reading.CALENDAR = orig_calendar
finally:
    server.should_exit = True

print("\n%d checks passed" % COUNT["n"])
