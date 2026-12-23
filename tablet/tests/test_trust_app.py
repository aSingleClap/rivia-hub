"""Emotion spec Step 6.9: the app's Layer 6 door (/phone/v1/screens/trust, /phone/v1/settings/trust, /phone/v1/turn/words),
over real HTTP through the bearer gate.
  1. GET: the card's data, even with nothing judged yet (says why)
  2. thumbs: one per message (a new press replaces the old), a thumbs down names an area, refused input saves nothing
  2b. your words: tablet code reads them; your text isn't kept; an edit replaces; a correction's area from her reply
  3. the app-v86 shims are gone (Dec 7, piece 3f, app v88 on the phone): no unlock route exists;
     GET /phone/v1/screens/trust has no "trust", "unlocks" or "days", and old state rows' trust and ladder are not passed on
  4. the off switch from the app, and it's on no MCP door
  5. settings: set and reset by piece; locked names refused
  6. app token only (no token 401, admin token 403); every method lands here; the MCP mount still works
  7. never a tool: no tool module imports it, it registers nothing, rivia_server hands it over as routes
    python test_trust_app.py
"""
import ast, json, os, secrets, socket, sys, tempfile, threading, time, urllib.error, urllib.request

import _paths  # tests/_paths.py: the one place tests learn where the code is
_paths.add_code_to_path()
TMP = tempfile.mkdtemp()
DOT = os.path.join(TMP, "dot")
os.makedirs(DOT, mode=0o700)
os.environ.update(RIVIA_DIR=os.path.join(TMP, "rivia"), RIVIA_HOME=os.path.join(TMP, "rivia"), RIVIA_DOTDIR=DOT,
                  RIVIA_DB=os.path.join(TMP, "auth.db"), HOME=TMP, RIVIA_JWT_KEY=secrets.token_hex(32),
                  RIVIA_SIGNIN_CHECK="0", RIVIA_GOOGLE_TOKEN_PATH=os.path.join(DOT, "google_token.json"))
os.environ.pop("RIVIA_TRUST_KILL", None)

import uvicorn  # noqa: E402
from starlette.applications import Starlette  # noqa: E402
from starlette.responses import PlainTextResponse  # noqa: E402
from starlette.routing import Route  # noqa: E402
import rivia_auth as ra  # noqa: E402
import rivia_server as rsw  # noqa: E402  (its route wrapper marks each turn private or not)
import rivia_normal as normal  # noqa: E402
import rivia_satisfaction as sat  # noqa: E402
import rivia_trust as trust  # noqa: E402
import rivia_trust_app as tapp  # noqa: E402
import rivia_trust_settings as tset  # noqa: E402

COUNT = {"n": 0}


def ok(cond, label):
    assert cond, label
    COUNT["n"] += 1
    print("  ok ·", label)


def standin_mcp():
    async def mcp(request):
        return PlainTextResponse("mcp mount")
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
    return server, "http://127.0.0.1:%d" % port


def http(p, token=None, body=None, method=None, raw=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(BASE + p, data=data, method=method or ("POST" if data is not None else "GET"))
    if token:
        req.add_header("authorization", "Bearer " + token)
    if data is not None:
        req.add_header("content-type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=10) as r_:
            text, status = r_.read().decode(), r_.status
    except urllib.error.HTTPError as e:
        text, status = e.read().decode(), e.code
    try:
        return status, json.loads(text)
    except ValueError:
        return status, text


server, BASE = serve(ra.build_app(app_mcp=standin_mcp(), admin_mcp=standin_mcp(), extra_routes=[rsw._logged_route(r) for r in tapp.routes()]))
APP = ra.mint_door_token("app", 1)["token"]
ADMIN = ra.mint_door_token("admin", 1)["token"]


def thumbs():
    c = normal.db_open()
    try:
        return [r for r in sat.rows(c) if r["source"] == "thumb"]
    finally:
        c.close()


print("1. GET")
st, r = http("/phone/v1/screens/trust", APP)
ok(st == 200 and r["ok"] and r["shadow"] and r["state"] is None and "thumbs" in r["note"],
   "nothing yet: an empty card that says why")
ok(not ({"trust", "unlocks", "days"} & set(r)), "the app-v86 shims (trust, unlocks, days) are gone (piece 3f)")
ok(set(r["hard_limits"]) == set(trust.HARD_LIMITS) and r["locked"], "hard limits shown read-only")
ok([p["piece"] for p in r["layers"][0]["pieces"]] == ["6.3", "6.4", "6.5"]
   and r["layers"][0]["layer"] == 6, "a small card of values per piece")
ok(set(r) >= {"layers", "notes", "locked", "history", "changed", "problems"} and isinstance(r["locked"], list),
   "values in /phone/v1/screens/progress's shape, so the app's small card reads them unchanged")

print("2. thumbs")
st, r = http("/phone/v1/settings/trust/feedback", APP, {"value": -1, "message_id": "m1",
                                                       "text": "The ride from the farm to home is 5 minutes"})
ok(st == 200 and r["saved"]["area"] == "chat", "a thumbs down is about her answers in chat (Dec 6)")
st, r = http("/phone/v1/settings/trust/feedback", APP, {"value": 1, "message_id": "m1", "text": "same message"})
ok(st == 200 and len(thumbs()) == 1 and thumbs()[0]["value"] == 1.0, "changed your mind: replaced, not added")
st, r = http("/phone/v1/settings/trust/feedback", APP, {"value": 3, "message_id": "m1"})
ok(st == 400 and r["code"] == "bad_value" and thumbs()[0]["value"] == 1.0, "a bad press saves nothing, keeps yours")
ok(http("/phone/v1/settings/trust/feedback", APP, {"value": 1})[0] == 400, "a thumb needs the message id")
ok(http("/phone/v1/settings/trust/feedback", APP, {"value": 1, "message_id": "m2", "door": "judge"})[0] == 400,
   "you can't send a door (or a quiet day) from the app")
ok(http("/phone/v1/settings/trust/feedback", APP, method="GET")[0] == 405, "GET on a write door: 405")

print("2b. your words")


def words():
    c = normal.db_open()
    try:
        return [r for r in sat.rows(c) if r["source"] == "words"]
    finally:
        c.close()


st, r = http("/phone/v1/turn/words", APP, {"message_id": "u1", "text": "What's for dinner"})
ok(st == 200 and not r["counted"] and words() == [], "nothing heard: nothing saved")
st, r = http("/phone/v1/turn/words", APP, {"message_id": "u1a", "text": "The weather is great, try again later"})
ok(st == 200 and not r["counted"] and words() == [], "D5 fix: bare praise words and 'try again later' aren't about her")
st, r = http("/phone/v1/turn/words", APP, {"message_id": "u1b", "text": "This doesn't work"})
ok(st == 200 and not r["counted"] and words() == [], "D5 fix: 'this doesn't work' with no reply of hers before it: not counted")
st, r = http("/phone/v1/turn/words", APP, {"message_id": "u1c", "text": "This doesn't work", "reply_text": "Try the blue door",
                                           "sent_at": 1_700_000_100_000, "reply_at": 1_700_000_040_000})
ok(st == 200 and r["counted"] and r["saved"]["value"] == -1.0, "...but right after her reply it is")
st, r = http("/phone/v1/turn/words", APP, {"message_id": "u1c", "text": "This doesn't work", "reply_text": "Try the blue door",
                                           "sent_at": 1_700_000_000_000 + 7_200_000, "reply_at": 1_700_000_000_000})
ok(st == 200 and not r["counted"] and words() == [], "...not two hours after it (and the same message id's old mark comes off)")
st, r = http("/phone/v1/turn/words", APP, {"message_id": "u2", "text": "That's wrong, I left on time",
                                           "reply_text": "The ride from the farm to home is 5 minutes"})
ok(st == 200 and r["counted"] and r["saved"]["value"] == -1.0 and r["saved"]["area"] == "chat",
   "a correction, about her answers in chat (Dec 6: no day-plan areas)")
_c = normal.db_open()
_kept = _c.execute("select text from trust_feedback where source = 'words'").fetchall()
_c.close()
ok(_kept == [(None,)] and words()[0]["note"] == "heard: that's wrong", "your message isn't kept, only what was heard")
st, r = http("/phone/v1/turn/words", APP, {"message_id": "u2", "text": "Thanks actually"})
ok(st == 200 and len(words()) == 1 and words()[0]["value"] == 1.0, "you edited it: the new reading replaces the old")
st, r = http("/phone/v1/turn/words", APP, {"message_id": "u2", "text": "never mind"})
ok(st == 200 and words() == [], "an edit that took it out takes the old signal off")
ok(http("/phone/v1/turn/words", APP, {"message_id": "u3", "text": "thanks", "value": 1})[0] == 400,
   "the app can't send a verdict, only your text: the tablet decides")
ok(http("/phone/v1/turn/words", APP, {"text": "thanks"})[0] == 400, "needs the message id")
ok(http("/phone/v1/turn/words", APP, {"message_id": "u4", "text": "x" * 5000})[0] in (400, 413), "too long refused")
ok(http("/phone/v1/turn/words")[0] == 401 and http("/phone/v1/turn/words", ADMIN, {"message_id": "u5", "text": "thanks"})[0]
   == 403, "app token only")

print("3. the app-v86 shims are gone")
unl = os.path.join(TMP, "rivia", "trust_unlocks.json")
with open(unl, "w") as f:
    f.write('{"version": 1, "on": {"speak_up": {"at": 1}}}')
ok(not hasattr(tapp, "handle_unlock") and not hasattr(tapp, "UNLOCK_PATH")
   and not hasattr(tapp, "RETIRED_TRUST"), "handle_unlock, UNLOCK_PATH and RETIRED_TRUST are gone")
ok(all("unlock" not in (getattr(r_, "path", None) or "") for r_ in tapp.routes()), "no unlock route")
st, r = http("/phone/v1/settings/trust/unlock", APP, {"unlock": "speak_up", "on": True})
ok(st == 404, "POST /phone/v1/settings/trust/unlock is not a route (404): %s %r" % (st, r))
ok(open(unl).read() == '{"version": 1, "on": {"speak_up": {"at": 1}}}', "trust_unlocks.json left on disk untouched")
import rivia_trust_shadow as tshadow  # noqa: E402
_c = normal.db_open()
tshadow.shadow_tick(_c, time.time())
_c.close()
st, r = http("/phone/v1/screens/trust", APP)
# What app v88's TabletTrustClient.parseSnapshot reads (all optional there): state.confidence, state.flags,
# kill.killed, hard_limits, actions, note, problems, thumbs, skills.
ok(st == 200 and r["state"] is not None, "after a tick the card has a state row")
old_row = dict(r["state"], at=r["state"]["at"] - 1, trust={"value": 0.2}, ladder={"speak_up": {"state": "earning"}})
_c = normal.db_open()
_c.execute("insert or replace into trust_state values(?,?)", (old_row["at"], json.dumps(old_row)))
_c.execute("delete from trust_state where at > ?", (old_row["at"],))
_c.close()
st, r = http("/phone/v1/screens/trust", APP)
ok("trust" not in r["state"] and "ladder" not in r["state"],
   "an older state row that still holds trust and ladder: neither is passed on")
ok(not ({"trust", "unlocks", "days"} & set(r)), "and the top level has no trust, unlocks or days")
ok({"scores", "confidence", "flags"} <= set(r["state"]) and isinstance(r["kill"]["killed"], bool)
   and {"hard_limits", "actions", "note", "problems", "thumbs", "skills"} <= set(r),
   "every key v88 reads is still there")

print("4. off switch")
st, r = http("/phone/v1/settings/trust/kill", APP, {"kill": True, "note": "testing"})
ok(st == 200 and r["kill"]["killed"], "switched off from the app")
st, r = http("/phone/v1/settings/trust/kill", APP, {"kill": False})
ok(st == 200 and not r["kill"]["killed"], "and back")
ok(http("/phone/v1/settings/trust/kill", APP, {"kill": "yes"})[0] == 400, "kill must be true or false")
acts = http("/phone/v1/screens/trust", APP)[1]["actions"]
ok({"killed", "unkilled"} <= {a["kind"] for a in acts}, "each is in the action log on the card")
_code = _paths.code_files()  # raises if it finds fewer than 50 files
_kill_users = sorted(os.path.basename(f) for f in _code
                     if os.path.basename(f).startswith("rivia_") and "set_kill" in open(f).read())
ok(_kill_users == ["rivia_agent_risk.py", "rivia_trust.py", "rivia_trust_app.py", "rivia_trust_shadow.py"],
   "the off switch is reached only from the app route and the tablet terminal, no MCP door: %r" % _kill_users)

print("5. settings")
st, r = http("/phone/v1/settings/trust", APP, {"set": {"sat.half_life_days": 20}, "note": "less"})
ok(st == 200 and r["edited"][0]["new"] == 20 and r["changed"] and r["history"][0]["note"] == "less",
   "a value saved; the reply carries the new values and the log")
st, r = http("/phone/v1/settings/trust", APP, {"set": {"report_only": 1}})
ok(st == 400 and r["code"] == "locked", "a locked name refused")
st, r = http("/phone/v1/settings/trust", APP, {"reset": "piece:6.3"})
ok(st == 200 and not os.path.exists(tset.path()), "reset by piece")
ok(http("/phone/v1/settings/trust", APP, raw=b"x" * 9000, method="POST")[0] == 413, "too big: 413")
ok(http("/phone/v1/settings/trust", APP, {"set": {}, "reset": "all"})[0] == 400, "both at once: 400")

print("6. the gate")
for p in ("/phone/v1/screens/trust", "/phone/v1/settings/trust", "/phone/v1/settings/trust/feedback",
          "/phone/v1/turn/words", "/phone/v1/settings/trust/skill", "/phone/v1/settings/trust/kill"):
    ok(http(p)[0] == 401 and http(p, ADMIN)[0] == 403, "%s: no token 401, admin token 403" % p)
ok(http("/phone/v1/screens/trust", APP, method="DELETE")[0] == 405, "DELETE: 405")
ok(http("/rivia/v1/mcp", APP, {"x": 1}) == (200, "mcp mount"), "/rivia/v1/mcp still reaches the MCP mount")


print("7. never a tool")


def imports(path):
    tr_ = ast.parse(open(path).read())
    out = set()
    for n in ast.walk(tr_):
        if isinstance(n, ast.Import):
            out |= {a.name for a in n.names}
        elif isinstance(n, ast.ImportFrom) and n.module:
            out.add(n.module)
    return out, tr_


TOOL_MODULES = {"rivia_tools", "rivia_admin", "rivia_battery", "rivia_gcal", "rivia_google", "rivia_store"}
STEP6 = {"rivia_trust", "rivia_trust_app", "rivia_trust_settings", "rivia_trust_shadow",
         "rivia_satisfaction", "rivia_area_confidence"}
present = [m for m in sorted(TOOL_MODULES)
           if (m + ".py") in {os.path.basename(p) for p in _paths.code_files()}]  # code_files() raises under 50
leaks = [m for m in present if imports(_paths.src(m + ".py"))[0] & STEP6]
ok(len(present) == len(TOOL_MODULES) and not leaks, "no tool module imports Step 6 (%d checked)" % len(present))
for m in sorted(STEP6):
    mods, tr_ = imports(_paths.src(m + ".py"))
    calls = {n.func.attr for n in ast.walk(tr_) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
    ok("tool" not in calls and not {x for x in mods if x.startswith(("fastmcp", "mcp", "rivia_tools"))},
       "%s registers no tool and doesn't touch the tool table" % m)
src = open(_paths.src("rivia_server.py")).read()
ok("+ trust_routes()" in src and "rivia_trust_app.routes()" in src, "rivia_server hands it over as routes")

server.should_exit = True
print("\n%d checks passed" % COUNT["n"])
