"""The layer and piece switches (rivia_toggles, /phone/v1/screens/toggles, /phone/v1/settings/toggles), from server-proposal.md, server-proposal-layer8.md and
BUILD.md (Nov 24, "Toggles first"). Throwaway RIVIA_DIR, HOME and auth.db; never touches ~/rivia.
  1. route: app token only (401 without, 403 admin); the exact GET shape, every piece with step; POST codes
  2. defaults: no file = today's behavior; a broken or half-written file = defaults, reported in problems
  3. the file holds only Jordan's choices; states are worked out on read; atomic writes; the change log
  4. cascades: l1 off forces l2 off and says why; turning l1 back on restores l2 to Jordan's last setting
  5. each switch stops its work (l4.collect, l4.dials, l5, l6.score, l6.words, l7, l7.2, l7.7, l7.8, l8, l1, l2, l2.8)
  6. the minute loop is split from Layer 4: RIVIA_BODY_COLLECTOR=0 with l5 on still ticks and scores
  7. 7.1 Flash writes through to Step 7's facts.flash_on (one value)
  8. env flags: the switches read them the same way the modules do; never a tool on any door
    python test_toggles.py
"""
import asyncio, json, os, secrets, socket, sqlite3, sys, tempfile, threading, time, urllib.error, urllib.request

import _paths  # tests/_paths.py: the one place tests learn where the code is
_paths.add_code_to_path()
TMP = tempfile.mkdtemp()
DOT = os.path.join(TMP, "dot")
RIVIA = os.path.join(TMP, "rivia")
os.makedirs(DOT, mode=0o700)
os.makedirs(RIVIA)
os.environ.update(RIVIA_DIR=RIVIA, RIVIA_HOME=RIVIA, RIVIA_DOTDIR=DOT, RIVIA_DB=os.path.join(TMP, "auth.db"),
                  HOME=TMP, RIVIA_JWT_KEY=secrets.token_hex(32), RIVIA_SIGNIN_CHECK="0",
                  RIVIA_GOOGLE_TOKEN_PATH=os.path.join(DOT, "google_token.json"),
                  RIVIA_NRC_LEXICON=os.path.join(TMP, "none.txt"))
for k in ("RIVIA_TRUST_KILL", "GEMINI_API_KEY", "RIVIA_BODY_COLLECTOR", "RIVIA_BODY_SHADOW", "RIVIA_PLAN_SHADOW",
          "RIVIA_TRUST_SHADOW", "RIVIA_DRIFT_WEEKLY", "RIVIA_APPRAISAL_SHADOW"):
    os.environ.pop(k, None)

import uvicorn  # noqa: E402
from starlette.applications import Starlette  # noqa: E402
from starlette.responses import PlainTextResponse  # noqa: E402
from starlette.routing import Route  # noqa: E402
import rivia_appraisal_app as aapp  # noqa: E402
import rivia_auth as ra  # noqa: E402
import rivia_server as rs  # noqa: E402  (its route wrapper marks each turn private or not)
import rivia_expression as ex  # noqa: E402
import rivia_body_collect as collect  # noqa: E402
import rivia_emotion_app as eapp  # noqa: E402
import rivia_normal as normal  # noqa: E402
import rivia_reading as rd  # noqa: E402
import rivia_reading_app as rapp  # noqa: E402
import rivia_reading_flash as flash  # noqa: E402
import rivia_reading_settings as rset  # noqa: E402
import rivia_style as st  # noqa: E402
import rivia_style_app as sapp  # noqa: E402
import rivia_toggles as tg  # noqa: E402
import rivia_toggles_app as tgapp  # noqa: E402
import rivia_trust_app as tapp  # noqa: E402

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


def http(p, token=None, body=None, method=None):
    data = json.dumps(body).encode() if body is not None else None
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


def wait_for(fn, s=5.0):
    t0 = time.time()
    while time.time() - t0 < s:
        if fn():
            return True
        time.sleep(0.05)
    return False


def clear():
    for f in (tg.path(), tg.log_path()):
        if os.path.exists(f):
            os.remove(f)


def piece(r, i):
    return [p for p in r["pieces"] if p["id"] == i][0]


def count(table):
    c = normal.db_open()
    try:
        try:
            return c.execute("select count(*) from %s" % table).fetchone()[0]
        except sqlite3.OperationalError:
            return 0
    finally:
        c.close()


st.her_state = lambda: {"name": "neutral", "intensity": "neutral", "a": 0.0, "rest_a": 0.0, "irritation": 0.0}
CAL = {"n": 0}


def fake_calendar(a, b):
    CAL["n"] += 1
    return []


rd.CALENDAR = fake_calendar
FLASH_CALLS = {"n": 0}
_real_flash_read = flash.read


def counting_flash(*a, **k):
    FLASH_CALLS["n"] += 1
    return _real_flash_read(*a, **k)


flash.read = counting_flash
server, BASE = serve(ra.build_app(app_mcp=standin_mcp(), admin_mcp=standin_mcp(),
                                  extra_routes=[rs._logged_route(r) for r in tapp.routes() + rapp.routes() + sapp.routes() + tgapp.routes()]
                                  + eapp.routes() + aapp.routes()))
APP = ra.mint_door_token("app", 1)["token"]
ADMIN = ra.mint_door_token("admin", 1)["token"]

print("1. route")
ok(http("/phone/v1/screens/toggles")[0] == 401, "no token: 401")
ok(http("/phone/v1/settings/toggles", body={"id": "l7", "on": False})[0] == 401, "POST without a token: 401")
ok(http("/phone/v1/screens/toggles", ADMIN)[0] == 403, "the admin token can't open the app's door")
ok(not os.path.exists(tg.path()), "nothing saved by a refused POST")
st_, r = http("/phone/v1/screens/toggles", APP)
ok(st_ == 200 and r["ok"] is True and r["version"] == 1 and r["note"] is None and r["problems"] == [],
   "GET: ok, version 1, no note, no problems")
KEYS = {"id", "layer", "step", "title", "where", "switchable", "value", "state", "needs", "needed_by", "why",
        "would_also_turn_off"}
ok(all(set(p) == KEYS for p in r["pieces"]), "every piece has exactly the contract's fields, step included")
ok(all(p["step"] is None or isinstance(p["step"], str) for p in r["pieces"]), "step is a string or null")
ok(all(isinstance(p["layer"], int) and (1 <= p["layer"] <= 9 or (p["layer"] == 10 and (p["id"] in ("speak.on_own", "agent.jobs.on", "ctx", "ctx.presence", "triggers", "ctx.location", "ctx.wifi", "ctx.motion", "notebooks", "health.data.on", "research.on") or p["id"].startswith(("app.", "skill.", "plugin.")))))
       for p in r["pieces"]), "layer is 1 to 9, or 10 for apps, skills, speak.on_own, agent.jobs.on and the context switches (Dec 19)")
layers = [p["layer"] for p in r["pieces"]]
ok(layers == sorted(layers) and set(range(1, 10)) <= set(layers) <= set(range(1, 11)),
   "screen order, Layers 1 to 9 (and optional Layer 10 Apps)")
for lay in (1, 2, 3, 5, 7, 8, 9):
    first = [p for p in r["pieces"] if p["layer"] == lay][0]
    ok(first["id"] == "l%d" % lay and first["step"] is None, "Layer %d's whole-layer switch is first, step null" % lay)
ok(all(p["state"] in ("on", "off", "off_by_parent", "off_by_env", "waiting", "nothing_to_switch", "always_on",
                      "phone") for p in r["pieces"]), "states are from the contract's list")
ok(all(k["kind"] in ("hard", "soft") for p in r["pieces"] for k in p["needs"] + p["needed_by"]), "needs kinds")
l7 = piece(r, "l7")
ok(l7["where"] == "tablet" and l7["switchable"] and l7["value"] is True and l7["state"] == "on" and l7["why"] is None,
   "l7: a tablet switch, on")
ok(set(l7["would_also_turn_off"]) == {"l7.1.flash", "l7.2", "l7.7", "l7.8", "l7.10", "l8", "l3.6", "l8.line"},
   "l7 would also turn off 7.1, 7.2, 7.7, 7.8, 7.10, Layer 8, 8.10 and 3.6 rewording: %s" % l7["would_also_turn_off"])
ok(tg.runs("l7.10"), "mood tint runs by default")
ok({"id": "l8", "kind": "hard"} in l7["needed_by"] and {"id": "l7.2", "kind": "hard"} in l7["needed_by"],
   "l7's needed_by names its hard dependents")
for pid, step, need in (("p1.5", "1.5", "l1"), ("p2.4", "2.4", "l2"), ("p6.3.thumbs", "6.3", None)):
    p = piece(r, pid)
    ok(p["where"] == "phone" and p["switchable"] and p["value"] is None and p["state"] == "phone"
       and p["step"] == step and ([n["id"] for n in p["needs"]] == ([need] if need else [])),
       "phone piece %s listed with where phone, value null, step %s" % (pid, step))
ok({"l2", "p1.5", "p2.4"} <= set(piece(r, "l1")["would_also_turn_off"]), "l1 would also turn off l2 and the phone dial")
ok("p2.4" in piece(r, "l2")["would_also_turn_off"], "l2 would also turn off the phone's 2.4 controls")
ok(piece(r, "l1.2")["state"] == "always_on" and not piece(r, "l1.2")["switchable"], "guardrail 1.2: always on")
ok(piece(r, "l7.9")["state"] == "nothing_to_switch" and piece(r, "l7.9")["why"] == "Part of the Flash read"
   and piece(r, "l7.9")["needs"] == [{"id": "l7.1.flash", "kind": "hard"}], "7.9: part of the Flash read")
ok(piece(r, "l4.2")["needs"] == [{"id": "l4.collect", "kind": "hard"}], "rows without a switch name the one covering them")
l8 = piece(r, "l8")
ok(l8["state"] == "on" and l8["why"].startswith("Live through 8.10"), "l8 on, live through 8.10 (Dec 4)")
l8line = piece(r, "l8.line")
ok(l8line["switchable"] and l8line["value"] is True and l8line["step"] == "8.10"
   and l8line["needs"] == [{"id": "l8", "kind": "hard"}], "8.10: its own switch, on, needs Layer 8")
ok(l8["needs"][0] == {"id": "l7", "kind": "hard"} and {n["kind"] for n in l8["needs"][1:]} == {"soft"},
   "l8 needs Layer 7 (hard), the rest soft")
ok(piece(r, "l8.9")["state"] == "always_on" and piece(r, "l8.6")["why"].startswith("Cursing is a value"),
   "Layer 8 rows as in the addendum")
ok(piece(r, "l4.8")["where"] == "tablet" and piece(r, "l4.8")["state"] == "on", "4.8 health tool: tablet, on")
for body, code in (({"id": "l7"}, "bad_request"), ({"id": "l7", "on": "no"}, "bad_request"),
                   ({"id": "l7", "on": False, "extra": 1}, "bad_request"), ({"id": "nope", "on": False}, "unknown_id"),
                   ({"id": "l1.2", "on": False}, "not_switchable"), ({"id": "l2.2", "on": False}, "not_switchable"),
                   ({"id": "l6.8", "on": False}, "not_switchable"), ({"id": "p1.5", "on": False}, "phone_piece")):
    s_, rr = http("/phone/v1/settings/toggles", APP, body)
    ok(s_ == 400 and rr["code"] == code and not os.path.exists(tg.path()), "%s refused: %s, nothing saved" % (body, code))
try:
    tg.set_switch("l7", False, door="app")
    refused = False
except tg.ToggleError as e:
    refused = e.code == "not_allowed"
ok(refused and not os.path.exists(tg.path()), "any door but app_button is refused, nothing saved")
ok(http("/phone/v1/screens/toggles", APP, method="DELETE")[0] == 405, "other methods: 405, never the MCP mount")

print("2. defaults equal today")
vals = tg.values()
ok(all(vals[i] == tg.DEFAULTS[i] for i in tg.SWITCHES if i != tg.FLASH) and vals[tg.FLASH] is True,
   "no file: every switch at the code's default")
ok(all(tg.runs(i) for i in ("l1", "l2", "l3", "l3.6", "l4.collect", "l4.dials", "l4.8", "l5", "l6.score",
                            "l6.words", "l7", "l7.1.flash", "l7.2", "l7.7", "l7.8", "l8")),
   "no file: everything that runs today runs (Layer 3 as packaged: on)")
ok(not tg.runs("l2.8") and piece(r, "l2.8")["state"] == "off_by_env", "2.8 weekly check: off, as today (env unset)")
with open(tg.path(), "w") as f:
    f.write('{"version": 1, "choices": {"l7": fal')
s_, r = http("/phone/v1/screens/toggles", APP)
ok(s_ == 200 and r["problems"] and "can't be read" in r["problems"][0] and piece(r, "l7")["state"] == "on",
   "half-written file: code defaults, reported in problems")
ok(tg.runs("l7"), "a broken file never switches anything off")
with open(tg.path(), "w") as f:
    json.dump({"version": 1, "choices": {"l7": "off"}}, f)
ok(tg.view()["problems"] and tg.runs("l7"), "a value that isn't on/off: defaults, reported")
with open(tg.path(), "w") as f:
    json.dump({"version": 1, "choices": {"l1.2": False}}, f)
ok(tg.view()["problems"] and tg.runs("l1"), "a guardrail in the file: ignored, reported")
clear()

print("3. only Jordan's choices are saved; atomic writes; the log")
s_, r = http("/phone/v1/settings/toggles", APP, {"id": "l7", "on": False, "note": "quiet week"})
ok(not tg.runs("l7.10"), "l7 off stops mood tint")
ok(s_ == 200 and piece(r, "l7")["value"] is False and piece(r, "l7")["state"] == "off",
   "POST answers with the full GET body after the change")
saved = json.load(open(tg.path()))
ok(saved == {"version": 1, "choices": {"l7": False}}, "toggles.json holds only the choice: %s" % saved)
ok(piece(r, "l8")["state"] == "off_by_parent" and piece(r, "l8")["why"] == "Off because Layer 7: Reading you is off",
   "Layer 8 is off because Layer 7 is (worked out, not saved)")
log = [json.loads(x) for x in open(tg.log_path())]
ok(len(log) == 1 and log[0]["who"] == "app_button" and log[0]["action"] == "set" and log[0]["note"] == "quiet week"
   and log[0]["changes"] == [{"what": "l7", "old": True, "new": False}] and isinstance(log[0]["at"], int),
   "one log line: who, what, old, new, when, note")
s_, r = http("/phone/v1/settings/toggles", APP, {"id": "l7", "on": True})
ok(s_ == 200 and json.load(open(tg.path())) == {"version": 1, "choices": {}} and len(open(tg.log_path()).readlines()) == 2,
   "back at the default: the choice is dropped from the file, and the change logged")
# A crash between the temp write and the replace leaves the old file whole.
tg.set_switch("l7.7", False, door="app_button")
before = open(tg.path()).read()
lines_before = len(open(tg.log_path()).readlines())
_real_replace = os.replace


def crash(*a, **k):
    raise OSError("power cut")


os.replace = crash
try:
    s_, rr = http("/phone/v1/settings/toggles", APP, {"id": "l7.8", "on": False})
finally:
    os.replace = _real_replace
ok(s_ == 500 and rr["code"] == "write_failed", "the failed write answers 500 write_failed")
ok(open(tg.path()).read() == before and json.load(open(tg.path()))["choices"] == {"l7.7": False},
   "the old toggles.json is intact")
ok(len(open(tg.log_path()).readlines()) == lines_before, "nothing logged for a change that wasn't saved")
ok(tg.runs("l7.8") and not tg.runs("l7.7"), "the switches read as before the crash")
clear()

print("4. cascades")
s_, r = http("/phone/v1/settings/toggles", APP, {"id": "l1", "on": False})
ok(piece(r, "l2")["state"] == "off_by_parent" and piece(r, "l2")["why"] == "Off because Layer 1: Her emotion is off"
   and piece(r, "l2")["value"] is True, "l1 off forces l2 off, says why; l2's own setting is kept")
s_, rr = http("/phone/v1/settings/toggles", APP, {"id": "l2", "on": True})
ok(s_ == 409 and rr["code"] == "parent_off" and rr["error"] == "Turn Layer 1: Her emotion on first",
   "turning l2 on while l1 is off: 409 parent_off, parent named")
s_, r = http("/phone/v1/settings/toggles", APP, {"id": "l1", "on": True})
ok(piece(r, "l2")["state"] == "on", "l1 back on restores l2 to on (Jordan's last setting)")
http("/phone/v1/settings/toggles", APP, {"id": "l2", "on": False})
http("/phone/v1/settings/toggles", APP, {"id": "l1", "on": False})
s_, r = http("/phone/v1/settings/toggles", APP, {"id": "l1", "on": True})
ok(piece(r, "l2")["state"] == "off" and piece(r, "l2")["value"] is False,
   "l1 back on restores l2 to off when that's what Jordan last set")
ok(piece(r, "l1")["would_also_turn_off"] == ["p1.5"], "with l2 off, turning l1 off would only take the phone dial")
clear()
s_, r = http("/phone/v1/settings/toggles", APP, {"id": "l4.collect", "on": False})
ok(piece(r, "l4.dials")["state"] == "off_by_parent" and piece(r, "l4.8")["state"] == "waiting"
   and piece(r, "l4.8")["why"].startswith("Waiting:"), "l4.collect off forces the dials off; the 4.8 tool waits (soft)")
s_, r = http("/phone/v1/settings/toggles", APP, {"id": "l5", "on": False})
ok(piece(r, "l6.score")["state"] != "waiting" and tg.runs("l6.score"),
   "l5 off leaves Layer 6 scoring on and not waiting: it reads nothing from Layer 5 (D3, Dec 7)")
ok(piece(r, "l6.score")["step"] == "6.3" and piece(r, "l6.score")["title"] == "Scoring hallucinations and rule-following",
   "l6.score keeps its id, now under 6.3 with a label that says what is scored")
clear()

print("5. each switch stops its work")


def fake_read(cursor=None, window_s=None):
    return {"battery": 80.0, "memory_used": 40.0}, {"local_ok": True}, None


CALLS = {"dials": 0, "plan": 0, "trust": 0, "appraisal": 0}


class FakeShadow:
    @staticmethod
    def shadow_tick(con, now):
        CALLS["dials"] += 1
        return {"share": (0.0, 0.0, 0.0)}


class FakeProgress:
    @staticmethod
    def enabled():
        return tg.env_allows("RIVIA_PLAN_SHADOW")

    @staticmethod
    def shadow_tick(con, now, body_share=(0.0, 0.0, 0.0)):
        CALLS["plan"] += 1
        con.execute("create table if not exists fake_progress_rows(n integer primary key, at integer)")
        con.execute("insert or replace into fake_progress_rows(n, at) values(?,?)", (CALLS["plan"], now))
        return {"scored": 1, "trend": {"direction": "flat"}, "mood": {"would_read": "neutral"}}


class FakeTrust:
    @staticmethod
    def enabled():
        return tg.env_allows("RIVIA_TRUST_SHADOW")

    @staticmethod
    def shadow_tick(con, now):
        CALLS["trust"] += 1
        return {"scores": {}, "killed": False}


class FakeAppraisal:
    @staticmethod
    def enabled():
        return os.environ.get("RIVIA_APPRAISAL_SHADOW", "1") != "0"

    @staticmethod
    def tick(con, now):
        CALLS["appraisal"] += 1
        return {"events": 0}


collect.shadow, collect.progress, collect.trust_shadow = FakeShadow, FakeProgress, FakeTrust
collect.appraisal = FakeAppraisal


def tick():
    for k in CALLS:
        CALLS[k] = 0
    return collect.collect_once(read=fake_read, now=int(time.time()))


out = tick()
ok(out["ok"] and out["stored"] == 2 and CALLS == {"dials": 1, "plan": 1, "trust": 1, "appraisal": 1},
   "defaults: reads, dials, Step 5, Step 6 and Step 3's event tick all run")
for sid, key in (("l4.dials", "dials"), ("l5", "plan"), ("l6.score", "trust"), ("l3", "appraisal")):
    tg.set_switch(sid, False, door="app_button")
    tick()
    ok(CALLS[key] == 0 and sum(CALLS.values()) == 3, "%s off: its tick work is skipped, the rest runs" % sid)
    clear()
os.environ["RIVIA_APPRAISAL_SHADOW"] = "0"
tick()
ok(CALLS["appraisal"] == 0 and CALLS["plan"] == 1, "RIVIA_APPRAISAL_SHADOW=0 stays the env master off for the tick")
os.environ.pop("RIVIA_APPRAISAL_SHADOW")
samples0, reads0 = count("samples"), count("reads")
tg.set_switch("l4.collect", False, door="app_button")
out = tick()
ok(out["ok"] and out.get("body") == "off" and CALLS == {"dials": 0, "plan": 1, "trust": 1, "appraisal": 1},
   "l4.collect off and l5 on: no body read, no dials, Steps 5, 6 and 3 still run")
ok(count("samples") == samples0 and count("reads") == reads0, "no body signal rows and no reads row while Layer 4 is off")
clear()

# Words copy, Step 7 and Step 8, over real HTTP.
ok(http("/phone/v1/screens/trust", APP)[0] == 200, "the app has opened Layer 6 (sets up its tables)")
http("/phone/v1/screens/reading", APP)
http("/phone/v1/screens/style", APP)
n_ms = int(time.time() * 1000)


def words(mid, text="I'm so tired today, long shift", **extra):
    return http("/phone/v1/turn/words", APP, dict({"message_id": mid, "text": text, "sent_at": n_ms}, **extra))


def reading_rows():
    return count("reading_messages")


def style_rows():
    return count("style_messages")


r0, s0, f0 = reading_rows(), style_rows(), FLASH_CALLS["n"]
s_, r = words("base1")
ok(s_ == 200 and wait_for(lambda: reading_rows() == r0 + 1 and style_rows() == s0 + 1),
   "defaults: the words copy feeds Step 7 and Step 8")
ok(wait_for(lambda: FLASH_CALLS["n"] == f0 + 1), "defaults: the Flash step runs (no key here, so no Gemini call)")

tg.set_switch("l7", False, door="app_button")
r0, s0, f0 = reading_rows(), style_rows(), FLASH_CALLS["n"]
s_, r = words("off7")
time.sleep(0.6)
ok(s_ == 200 and reading_rows() == r0 and style_rows() == s0 and FLASH_CALLS["n"] == f0,
   "l7 off: Step 6 still answers 200; no reading_* row, no style_* row, no Flash call")
ok(piece(http("/phone/v1/screens/toggles", APP)[1], "l8")["state"] == "off_by_parent", "and GET shows Layer 8 off_by_parent")
clear()

tg.set_switch("l6.words", False, door="app_button")
fb0, r0 = count("trust_feedback"), reading_rows()
s_, r = words("off6w", "thanks, perfect, that was great")
ok(s_ == 200 and r["ok"] and r["counted"] is False and "switched off" in r["note"], "l6.words off: 200, nothing counted")
ok(wait_for(lambda: reading_rows() == r0 + 1) and count("trust_feedback") == fb0,
   "l6.words off and l7 on: Step 7 still reads the copy; no Step 6 signal saved")
clear()

tg.set_switch("l8", False, door="app_button")
r0, s0 = reading_rows(), style_rows()
words("off8")
ok(wait_for(lambda: reading_rows() == r0 + 1) and (time.sleep(0.4) or style_rows() == s0),
   "l8 off: reading_* rows written, no style_* rows")
s_, r = http("/phone/v1/screens/style", APP)
ok(s_ == 200 and r["note"].startswith("Layer 8 is switched off"), "/phone/v1/screens/style keeps answering, with a note")
clear()

tg.set_switch("l7.2", False, door="app_button")
CAL["n"] = 0
c = normal.db_open()
try:
    ok(rd.situation(c, time.time() - 50 * 86400, time.time()) == "other" and CAL["n"] == 0,
       "l7.2 off: no calendar read, the message counts as 'other'")
finally:
    c.close()
clear()
CAL["n"] = 0
c = normal.db_open()
try:
    rd.situation(c, time.time() - 40 * 86400, time.time())   # a day Step 7 hasn't read (it keeps each day's shifts)
    ok(CAL["n"] >= 1, "l7.2 on: the calendar is read (faked here)")
finally:
    c.close()

tg.set_switch("l7.7", False, door="app_button")
c = normal.db_open()
try:
    p0 = c.execute("select count(*) from reading_patterns").fetchone()[0]
    ok(rd.find_patterns(c) == [] and c.execute("select count(*) from reading_patterns").fetchone()[0] == p0,
       "l7.7 off: no pattern guesses worked out or saved")
finally:
    c.close()
clear()

tg.set_switch("l7.8", False, door="app_button")
l0, r0 = count("reading_log"), reading_rows()
words("off78", "UGH whatever")
ok(wait_for(lambda: reading_rows() == r0 + 1) and (time.sleep(0.3) or count("reading_log") == l0),
   "l7.8 off: the message is read, nothing judged, no would-be question logged")
clear()

# Layer 1 and Layer 2 switches on the emotion button.
s_, r = http("/phone/v1/screens/emotion", APP)
ok(s_ == 200 and "note" not in r, "defaults: /phone/v1/screens/emotion answers exactly as before (no note)")
tg.set_switch("l1", False, door="app_button")
s_, r = http("/phone/v1/settings/emotion", APP, {"nudge": {"dv": 0.1}})
ok(s_ == 409 and r["code"] == "layer_off" and r["error"] == "Layer 1 is off", "l1 off: the dial's write refused")
s_, r = http("/phone/v1/screens/emotion", APP)
ok(s_ == 200 and r["ok"] and r["note"].startswith("Layer 1 is off"), "l1 off: GET still answers and says off")
clear()
tg.set_switch("l2", False, door="app_button")
ok(not tg.runs("l7.10"), "l2 off stops mood tint")
ok(http("/phone/v1/settings/emotion", APP, {"unlock": True})[0] == 200, "l2 off: unlock still answers (not a write)")
s_, r = http("/phone/v1/settings/emotion", APP, {"nudge": {"dv": 0.1}, "layer": "mood", "tag": "test"})
ok(s_ == 409 and r["error"] == "Layer 2 is off", "l2 off: a mood write refused")
s_, r = http("/phone/v1/settings/emotion", APP, {"nudge": {"dv": 0.05}})
ok(s_ == 200 and r["ok"], "l2 off: Layer 1's own emotion dial still works")
clear()

# 2.8: the switch and RIVIA_DRIFT_WEEKLY must both allow it.
os.environ["RIVIA_DRIFT_WEEKLY"] = "1"
ok(not tg.runs("l2.8") and piece(tg.view(), "l2.8")["state"] == "off", "env 1, switch at its default (off): no run")
tg.set_switch("l2.8", True, door="app_button")
ok(tg.runs("l2.8"), "env 1 and the switch on: runs")
os.environ.pop("RIVIA_DRIFT_WEEKLY")
ok(not tg.runs("l2.8") and piece(tg.view(), "l2.8")["state"] == "off_by_env", "env unset: off by env, whatever the switch")
s_, r = http("/phone/v1/settings/toggles", APP, {"id": "l2.8", "on": True})
ok(s_ == 409 and r["code"] == "env_off" and "RIVIA_DRIFT_WEEKLY" in r["error"], "turning it on: 409 env_off")
clear()
src = open(_paths.src("rivia_gcal.py")).read()
ok('toggles.runs("l2.8")' in src and "drift_weekly.enabled() and toggles.runs" in src, "the drift block checks both")

print("6. the minute loop is split from Layer 4")
os.environ["RIVIA_BODY_COLLECTOR"] = "0"
ok(collect.loop_enabled(), "RIVIA_BODY_COLLECTOR=0 with Steps 5 and 6 allowed: the loop still starts")
s_, r = http("/phone/v1/screens/toggles", APP)
ok(piece(r, "l4.collect")["state"] == "off_by_env" and piece(r, "l4.collect")["why"].startswith("Off by env flag "
   "RIVIA_BODY_COLLECTOR") and piece(r, "l4.dials")["state"] == "off_by_parent" and piece(r, "l5")["state"] == "on",
   "GET: Layer 4 off by env, the dials off by parent, Layer 5 on")
s_, r = http("/phone/v1/settings/toggles", APP, {"id": "l4.collect", "on": True})
ok(s_ == 409 and r["code"] == "env_off", "turning Layer 4 on while its env flag is off: 409 env_off")
ticks = {"n": 0}
days0, samples0 = count("fake_progress_rows"), count("samples")


async def one_tick_loop():
    calls = {"n": 0}

    async def sleep(_s):
        calls["n"] += 1
        if calls["n"] > 1:
            raise asyncio.CancelledError

    def t():
        ticks["n"] += 1
        return collect.collect_once(read=fake_read, now=int(time.time()))
    try:
        await collect.loop(sleep=sleep, tick=t, first_delay=0, log=lambda m: None)
    except asyncio.CancelledError:
        pass


asyncio.run(one_tick_loop())
ok(ticks["n"] == 1 and count("fake_progress_rows") == days0 + 1, "a tick still writes its progress row")
ok(count("samples") == samples0, "and no body signal rows")


async def started():
    import rivia_server
    task = rivia_server.start_body_collector()
    ok(task is not None, "the server starts the loop with RIVIA_BODY_COLLECTOR=0")
    task.cancel()
    try:
        await task
    except (asyncio.CancelledError, Exception):  # noqa: BLE001
        pass


asyncio.run(started())
os.environ.update(RIVIA_PLAN_SHADOW="0", RIVIA_TRUST_SHADOW="0")
ok(collect.loop_enabled(), "with only Step 3's tick allowed by env, the loop still starts")
os.environ["RIVIA_APPRAISAL_SHADOW"] = "0"
ok(not collect.loop_enabled(), "with Layer 4, Steps 5, 6 and 3 all off by env, the loop doesn't start")
for k in ("RIVIA_BODY_COLLECTOR", "RIVIA_PLAN_SHADOW", "RIVIA_TRUST_SHADOW", "RIVIA_APPRAISAL_SHADOW"):
    os.environ.pop(k)
ok(collect.loop_enabled(), "env flags back to unset: the loop starts as today")

print("7. the Flash switch writes through to Step 7's setting")
s_, r = http("/phone/v1/settings/toggles", APP, {"id": "l7.1.flash", "on": False})
ok(s_ == 200 and piece(r, "l7.1.flash")["value"] is False and piece(r, "l7.1.flash")["state"] == "off",
   "7.1 off from the switches")
ok(rset.effective()["values"]["facts.flash_on"] == 0, "Step 7's facts.flash_on is 0: one value, not two")
ok(not os.path.exists(tg.path()) or "l7.1.flash" not in json.load(open(tg.path()))["choices"],
   "the Flash value isn't copied into toggles.json")
ok(piece(r, "l8")["state"] == "waiting", "Layer 8 waits (soft) while the Flash read is off")
rset.save({"facts.flash_on": 1}, door="app_button")
ok(piece(http("/phone/v1/screens/toggles", APP)[1], "l7.1.flash")["value"] is True, "set back from Step 7's card: the switch follows")
clear()

print("7b. Layer 3 (Step 3)")
s_, r = http("/phone/v1/screens/toggles", APP)
l3 = piece(r, "l3")
ok(l3["switchable"] and l3["value"] is True and l3["state"] == "on" and l3["step"] is None and l3["where"] == "tablet",
   "l3: a whole-layer tablet switch, on by default (as packaged)")
ok(piece(r, "l3.6")["state"] == "on" and piece(r, "l3.6")["needs"] == [{"id": "l3", "kind": "hard"},
                                                                       {"id": "l7.1.flash", "kind": "hard"}],
   "3.6 rewording: on, needs Layer 3 and the 7.1 Flash read (hard)")
ok(piece(r, "l3.8")["state"] == "always_on" and not piece(r, "l3.8")["switchable"], "3.8 fact check: always on")
ok({n["id"] for n in piece(r, "l3.4")["needs"]} == {"l3", "l7", "l7.1.flash"}
   and all(n["kind"] == "hard" for n in piece(r, "l3.4")["needs"]), "message events need l7 and l7.1.flash (hard)")
ok(all(p["state"] == "nothing_to_switch" and p["step"] for p in r["pieces"] if p["layer"] == 3
       and p["id"] not in ("l3", "l3.6", "l3.8")), "the other Layer 3 rows: nothing to switch, each with its step")
ok([p["step"] for p in r["pieces"] if p["layer"] == 3] == [None] + ["3.%d" % i for i in range(1, 10)],
   "Layer 3 rows in step order 3.1 to 3.9")
ok(l3["would_also_turn_off"] == ["l3.6"], "turning Layer 3 off would also turn off rewording")
ok(http("/phone/v1/settings/toggles", APP, {"id": "l3.8", "on": False})[1]["code"] == "not_switchable", "3.8 can't be switched")
ok(http("/phone/v1/screens/appraisal")[0] == 401 and http("/phone/v1/turn/reply", body={"message_id": "x", "text": "y"})[0] == 401,
   "/phone/v1/screens/appraisal and its reply copy: app token only")
ok("switched_off" not in http("/phone/v1/screens/appraisal", APP)[1], "defaults: the Layer 3 card has no switched-off note")
s_, r = http("/phone/v1/settings/toggles", APP, {"id": "l3", "on": False})
ok(piece(r, "l3.6")["state"] == "off_by_parent" and piece(r, "l3.6")["why"] == "Off because Layer 3: Reactions is off",
   "l3 off forces 3.6 off and says why")
ok(http("/phone/v1/settings/toggles", APP, {"id": "l3.6", "on": True})[1]["code"] == "parent_off", "3.6 on while l3 is off: 409")
ok(http("/phone/v1/screens/appraisal", APP)[1]["switched_off"].startswith("Layer 3 is switched off"), "the card says Layer 3 is off")
ok(not flash.events_on() and flash.body("hello")["system_instruction"] == flash.RATER_PLAIN
   and "events" not in flash.body("hello")["response_format"]["schema"]["properties"],
   "l3 off: Step 7's Flash call goes out without Step 3's event menu")
clear()
ok(flash.events_on() and flash.body("hello")["system_instruction"] == flash.RATER
   and "events" in flash.body("hello")["response_format"]["schema"]["properties"],
   "l3 on: the event menu rides in the same call, as packaged")
tg.set_switch("l7.1.flash", False, door="app_button")
ok(piece(tg.view(), "l3.6")["state"] == "off_by_parent" and not tg.runs("l3.6"), "7.1 Flash off forces 3.6 off")
rset.save({"facts.flash_on": 1}, door="app_button")
tg.set_switch("l3.6", False, door="app_button")
c = normal.db_open()
try:
    ex.prepare(c)
    words_ = "This is a long friendly reply about nothing in particular that rambles on for well over fifteen words " \
             "so it would qualify for rewording."
    row = ex.take_reply({"message_id": "rw1", "text": words_, "at": int(time.time() * 1000), "tool_only": False}, con=c)
    if row and row["outcome"] == "waiting":
        ok(ex.reword("rw1", con=c) == "off", "3.6 off: no rewording call, the outcome is 'off'")
    else:
        ok(row is not None, "reply copy kept (outcome %s)" % (row or {}).get("outcome"))
finally:
    c.close()
ok(http("/phone/v1/screens/appraisal", APP)[1]["switched_off"].startswith("3.6 rewording is switched off"), "the card says so")
clear()

print("8. env flags and never a tool")
import rivia_body_shadow as real_shadow  # noqa: E402
import rivia_drift_weekly as real_drift  # noqa: E402
import rivia_progress as real_progress  # noqa: E402
import rivia_trust_shadow as real_trust  # noqa: E402
CHECKS = (("RIVIA_BODY_COLLECTOR", collect.enabled), ("RIVIA_BODY_SHADOW", collect.shadow_enabled),
          ("RIVIA_PLAN_SHADOW", real_progress.enabled), ("RIVIA_TRUST_SHADOW", real_trust.enabled),
          ("RIVIA_DRIFT_WEEKLY", real_drift.enabled))
for name, fn in CHECKS:
    agree = True
    for v in (None, "1", "0", "false", "off", "no", "yes", " 0 ", "OFF"):
        if v is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = v
        agree = agree and fn() == tg.env_allows(name)
    os.environ.pop(name, None)
    ok(agree, "%s reads the same in the switches as in its own module" % name)
ok(real_shadow is not None, "the dials module still loads")
import ast  # noqa: E402
for f in ("rivia_toggles.py", "rivia_toggles_app.py"):  # (Layer 3's own modules are checked by test_appraisal_app)
    tree = ast.parse(open(_paths.src(f)).read())
    mods = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names} | \
        {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
    calls = {n.func.attr for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
    ok("tool" not in calls and not {m for m in mods if m.startswith(("fastmcp", "mcp", "rivia_tools"))}
       and "rivia_emotion" not in mods and ("rivia_" + "inject") not in str(mods),   # split: test_inject scans for the name
       "%s registers no tool" % f)
top = {a.name for n in ast.parse(open(_paths.src("rivia_toggles.py")).read()).body
       if isinstance(n, ast.Import) for a in n.names}
ok(top <= {"json", "os", "time"}, "rivia_toggles imports only the standard library at load time: %s" % sorted(top))
src = open(_paths.src("rivia_server.py")).read()
ok("+ toggles_routes()" in src and "rivia_toggles_app.routes()" in src and "app_mcp.tool" not in src,
   "rivia_server hands the switches to build_app as a route, not to app_mcp")
ok(http("/rivia/v1/mcp", APP)[1] == "mcp mount", "the /app MCP mount still answers beside it")

print("9. Layer 10 connector switches and the reset-trap fix")
try:
    p_conn = tg.add_connector_switch("demo", "Demo connector")
    ok(p_conn["id"] == "connector.demo" and p_conn["layer"] == 10 and p_conn["step"] is None
       and p_conn["title"] == "Demo connector" and p_conn["kind"] == "switch" and p_conn["default"] is False
       and p_conn["env"] == "RIVIA_CONNECTORS" and p_conn["needs"] == [] and p_conn["where"] == "tablet"
       and p_conn["why"] is None, "add_connector_switch builds the exact layer-10 connector piece")
    count_before = len(tg.P)
    tg.add_connector_switch("demo", "Demo connector")
    ok(len(tg.P) == count_before, "add_connector_switch is idempotent")
    ok("connector.demo" in tg.BY_ID and "connector.demo" in tg.SWITCHES and tg.DEFAULTS["connector.demo"] is False
       and not tg.runs("connector.demo"), "connector.demo is registered and off by default")

    s_, r = http("/phone/v1/screens/toggles", APP)
    ok(s_ == 200 and piece(r, "connector.demo")["layer"] == 10 and piece(r, "connector.demo")["state"] == "off"
       and not any(p["id"] == "app.demo" for p in r["pieces"]),
       "GET /phone/v1/screens/toggles exposes layer-10 connector as connector.demo (off), no app.demo alias")
    ok(all(isinstance(p["layer"], int) and (1 <= p["layer"] <= 9 or (p["layer"] == 10 and (p["id"] in ("speak.on_own", "agent.jobs.on", "ctx", "ctx.presence", "triggers", "ctx.location", "ctx.wifi", "ctx.motion", "notebooks", "health.data.on", "research.on") or p["id"].startswith(("app.", "connector.", "skill.", "plugin.")))))
           for p in r["pieces"]), "with connector.demo loaded, layer 10 is still for connectors, skills and speak.on_own and agent.jobs.on")
    layers_with_conn = [p["layer"] for p in r["pieces"]]
    ok(layers_with_conn == sorted(layers_with_conn) and set(layers_with_conn) == set(range(1, 11)),
       "screen order stays non-decreasing with layer 10 at the end")

    import rivia_ping_app as ping_app  # noqa: E402
    ok("connector.demo" in ping_app.switches_map() and ping_app.switches_map()["connector.demo"] is False
       and "app.demo" not in ping_app.switches_map(),
       "ping switches_map includes connector.demo automatically, with no app.demo alias")

    os.environ["RIVIA_CONNECTORS"] = "0"
    ok(not tg.runs("connector.demo") and piece(tg.view(), "connector.demo")["state"] == "off_by_env",
       "RIVIA_CONNECTORS=0 forces connector.demo off_by_env")
    ok(http("/phone/v1/settings/toggles", APP, {"id": "connector.demo", "on": True})[0] == 409,
       "turning connector.demo on while RIVIA_CONNECTORS=0 returns 409 env_off")
    os.environ.pop("RIVIA_CONNECTORS", None)

    # Reset-trap fix: an unknown id does NOT reset other switches, and set_switch preserves it.
    clear()
    with open(tg.path(), "w") as f:
        json.dump({"version": 1, "choices": {"l7": False, "connector.later": True}}, f)
    v_unk = tg.view()
    ok(not tg.runs("l7") and piece(v_unk, "l7")["value"] is False and piece(v_unk, "l7")["state"] == "off",
       "an unknown id in toggles.json does not reset other switches")
    ok(bool(v_unk["problems"]) and "connector.later" in v_unk["problems"][0],
       "the unknown id is noted plainly in problems")

    tg.set_switch("l5", False, door="app_button")
    saved_after = json.load(open(tg.path()))["choices"]
    ok(saved_after == {"connector.later": True, "l5": False, "l7": False},
       "set_switch preserves the unknown id unchanged in toggles.json: %s" % saved_after)

    tg.set_switch("l7", True, door="app_button")
    saved_after2 = json.load(open(tg.path()))["choices"]
    ok(saved_after2 == {"connector.later": True, "l5": False},
       "resetting a known switch to its default still preserves the unknown id: %s" % saved_after2)

    # Once the connector loads, its saved choice applies automatically and problems clears.
    tg.add_connector_switch("later", "Later connector")
    v_loaded = tg.view()
    ok(tg.runs("connector.later") and piece(v_loaded, "connector.later")["value"] is True
       and piece(v_loaded, "connector.later")["state"] == "on" and v_loaded["problems"] == [],
       "a connector switch's saved value applies once the connector loads and clears problems")

    # A non-bool value for a KNOWN id still rejects the whole file as today.
    with open(tg.path(), "w") as f:
        json.dump({"version": 1, "choices": {"l5": "no", "connector.later": True}}, f)
    v_bad = tg.view()
    ok(bool(v_bad["problems"]) and tg.runs("l5") and not tg.runs("connector.later"),
       "a non-bool value for a known id still rejects the whole file")
finally:
    os.environ.pop("RIVIA_CONNECTORS", None)
    tg.remove_connector_switch("demo")
    tg.remove_connector_switch("later")
    clear()

# T170: plugin.<name> switches come and go like skill.<name>, and a plugin that lists a skill or routine gates it
print("T170. Plugin switches and gates")
try:
    sw = tg.add_plugin_switch("demo_bundle", "Demo bundle")
    ok(sw["id"] == "plugin.demo_bundle" and sw["layer"] == 10 and sw["default"] is False and sw["kind"] == "switch"
       and "plugin.demo_bundle" in tg.SWITCHES and tg.DEFAULTS["plugin.demo_bundle"] is False,
       "add_plugin_switch registers a layer-10 switch that is OFF by default")
    ok(tg.add_plugin_switch("demo_bundle", "Demo bundle again")["title"] == "Demo bundle again"
       and [p["id"] for p in tg.P].count("plugin.demo_bundle") == 1, "adding it twice updates it (idempotent)")
    for bad in ("", "  ", None, 5):
        try:
            tg.add_plugin_switch(bad, "t")
            ok(False, "a bad plugin switch name %r was accepted" % (bad,))
        except ValueError:
            ok(True, "a bad plugin switch name %r is refused" % (bad,))
    ok(not tg.runs("plugin.demo_bundle"), "off until Jordan turns it on")
    tg.set_switch("plugin.demo_bundle", True, door="app_button")
    ok(tg.runs("plugin.demo_bundle") and piece(tg.view(), "plugin.demo_bundle")["state"] == "on", "his button turns it on")
    try:
        tg.set_switch("plugin.demo_bundle", False, door="rivia")
        ok(False, "another door changed a plugin switch")
    except tg.ToggleError as e:
        ok(e.status == 403 and tg.runs("plugin.demo_bundle"), "any door but the app's button is refused (403)")
    tg.add_skill_switch("demo_skill", "Demo skill")
    tg.add_routine_switch("demo_routine", "Demo routine")
    tg.set_switch("skill.demo_skill", True, door="app_button")
    tg.set_switch("routine.demo_routine", True, door="app_button")
    tg.set_switch("plugin.demo_bundle", False, door="app_button")
    ok(tg.runs("skill.demo_skill") and tg.runs("routine.demo_routine"), "with no gate set, a skill and routine run as before")
    tg.set_plugin_gates({"skill.demo_skill": ["plugin.demo_bundle"], "routine.demo_routine": ["plugin.demo_bundle"]})
    sts = tg.states()
    ok(sts["skill.demo_skill"][0] == "off_by_parent" and sts["routine.demo_routine"][0] == "off_by_parent"
       and "Demo bundle" in sts["skill.demo_skill"][1] and not tg.runs("skill.demo_skill") and not tg.runs("routine.demo_routine"),
       "a gated skill and routine are quiet while their plugin is off, and the state says why: %s" % (sts["skill.demo_skill"],))
    ok(tg.values()["skill.demo_skill"] is True and tg.values()["routine.demo_routine"] is True,
       "their own saved choices are untouched (nothing is saved, nothing is turned off for good)")
    tg.set_switch("plugin.demo_bundle", True, door="app_button")
    ok(tg.runs("skill.demo_skill") and tg.runs("routine.demo_routine"), "plugin on: they run again, as their own switches say")
    tg.set_switch("skill.demo_skill", False, door="app_button")
    ok(not tg.runs("skill.demo_skill"), "plugin on does not switch a skill on by itself")
    tg.set_plugin_gates({"skill.demo_skill": ["plugin.nope", "l1"], "connector.x": ["plugin.demo_bundle"], "l5": ["plugin.demo_bundle"]})
    ok(tg.PLUGIN_GATES == {"skill.demo_skill": ["plugin.nope"]},
       "a gate only applies to a skill or routine and only names plugin switches: %s" % tg.PLUGIN_GATES)
    tg.set_plugin_gates({"routine.demo_routine": ["plugin.gone"]})
    tg.set_switch("routine.demo_routine", True, door="app_button")
    ok(tg.runs("routine.demo_routine"), "a gate naming a plugin switch that doesn't exist is ignored (never silences by mistake)")
    ok(tg.remove_plugin_switch("demo_bundle") is True and "plugin.demo_bundle" not in tg.BY_ID
       and tg.remove_plugin_switch("demo_bundle") is False, "remove_plugin_switch removes it once")
finally:
    tg.set_plugin_gates({})
    for _n in ("demo_bundle",):
        tg.remove_plugin_switch(_n)
    tg.remove_skill_switch("demo_skill")
    tg.remove_routine_switch("demo_routine")
    clear()

# A standalone settings process has no memory package to wake.
from unittest.mock import patch
with patch.dict(sys.modules, {"rivia_embed": None}):
    tg.set_switch("l9", False, door="app_button")
    tg.set_switch("l9", True, door="app_button")
    ok(tg.runs("l9"), "a core-only caller can re-enable memory without the index loop")

server.should_exit = True
print("\n%d checks passed" % COUNT["n"])
