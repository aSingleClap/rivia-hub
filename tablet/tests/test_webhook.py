"""W4: triggers that fire when a secret web address is called (POST /hook/v1/<secret>).

Everything goes through the real public server (rivia_server.public_app behind uvicorn on a spare local port) with a
throwaway RIVIA_DIR and made-up secrets. Switches, rivia_context, the talk queue and the routine's work are faked here.
Nothing touches ~/rivia, ~/.rivia or the network.
    python test_webhook.py
"""
import http.client
import json
import logging
import os
import re
import secrets
import socket
import sqlite3
import sys
import tempfile
import threading
import time
import types

TMP = tempfile.mkdtemp()
DOT = os.path.join(TMP, "dot")
os.makedirs(DOT, mode=0o700)
os.environ.update(
    HOME=TMP, RIVIA_DIR=TMP, RIVIA_HOME=TMP, RIVIA_DOTDIR=DOT, RIVIA_DB=os.path.join(TMP, "auth.db"),
    RIVIA_ADMIN_TOKEN_PATH=os.path.join(TMP, "admin.token"), RIVIA_TRUST_KILL="0", RIVIA_ROUTINES="0",
    RIVIA_ISSUER="https://mcp.rivia.observer", RIVIA_JWT_KEY=secrets.token_hex(32), RIVIA_SIGNIN_CHECK="0",
)
os.environ.pop("RIVIA_CONNECTORS_DIR", None)
os.environ.pop("RIVIA_APPS_DIR", None)

import _paths  # noqa: E402

_paths.add_code_to_path()

import uvicorn  # noqa: E402

import rivia_agent_pause as pause  # noqa: E402
import rivia_auth as ra  # noqa: E402
import rivia_hook_app as hook  # noqa: E402
import rivia_registry as registry  # noqa: E402
import rivia_routines as routines  # noqa: E402
import rivia_server as rs  # noqa: E402
import rivia_speak as speak  # noqa: E402
import rivia_taint as taint  # noqa: E402
import rivia_toggles as toggles  # noqa: E402
import rivia_triggers as trg  # noqa: E402
import rivia_triggers_app as tapp  # noqa: E402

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


SWITCHES = {"ctx": True, "triggers": True, "connector.gmail": True}
_real_runs = toggles.runs
toggles.runs = lambda pid: SWITCHES.get(pid, False) if (
    pid in ("ctx", "triggers", "connector.gmail") or pid.startswith("ctx.")) else _real_runs(pid)
fake_ctx = types.ModuleType("rivia_context")
fake_ctx.trigger_level = lambda: 3
fake_ctx.get_settings = lambda: {"keep_days": 30, "trigger_level": 3}
fake_ctx.current = lambda now=None: {}
sys.modules["rivia_context"] = fake_ctx

TALK = []
speak.enqueue = lambda topic, why, source, source_id, *, now=None, con=None, untrusted=False, once=False: (
    TALK.append({"topic": topic, "why": why, "source_id": source_id, "untrusted": untrusted}) or len(TALK))

RUNS = []


def fake_exec(rec, *, now_ts, practice=False, ignore_switch=False, force_outside=False):
    RUNS.append({"name": rec["name"], "force_outside": force_outside, "tainted": taint.is_tainted(now_ts)})
    return {"status": "ok", "calls": [{"tool": "x_read"}],
            "deferred": {"results": "r", "outside": force_outside, "speak": False}}


routines._execute_routine = fake_exec
routines._is_enabled = lambda rec: True
# ---------- the real public server, access log into a file ----------
LOG_FILE = os.path.join(TMP, "access.log")
handler = logging.FileHandler(LOG_FILE)
handler.setFormatter(rs._AccessFormatter())
access = logging.getLogger("uvicorn.access")
access.addHandler(handler)
access.setLevel(logging.INFO)
access.propagate = False

with socket.socket() as s:
    s.bind(("127.0.0.1", 0))
    PORT = s.getsockname()[1]
server = uvicorn.Server(uvicorn.Config(rs.public_app(), host="127.0.0.1", port=PORT, log_config=None, proxy_headers=True))
threading.Thread(target=server.run, daemon=True).start()
for _ in range(200):
    if server.started:
        break
    time.sleep(0.05)
routines._ROUTINES["hook_routine"] = {
    "speak": False, "name": "hook_routine", "label": "hook_routine", "summary": "x", "version": "1", "connector": None,
    "author": "claude-code", "runs": {"type": "tool", "tool": "x_read", "args": {}},
    "schedule": {"on_trigger": "Doorbell"}, "md_text": None, "folder": "/nonexistent"}
TOKEN = ra.mint_door_token("app")["token"]
ADMIN = ra.mint_door_token("admin")["token"]


def raw(method, path, headers=None, body=None, token=None):
    """One request, path sent exactly as given (no tidying). Returns (status, body bytes)."""
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=10)
    h = dict(headers or {})
    if token:
        h["authorization"] = "Bearer " + token
    try:
        c.putrequest(method, path, skip_accept_encoding=True)
        for k, v in h.items():
            c.putheader(k, v)
        if body is not None:
            c.putheader("Content-Length", str(len(body)))
        c.endheaders()
        if body:
            try:
                c.send(body)
            except OSError:
                pass   # the server answered before reading it all
        r = c.getresponse()
        return r.status, r.read()
    finally:
        c.close()


def app_post(body):
    st, data = raw("POST", "/phone/v1/settings/triggers", {"content-type": "application/json"},
                   json.dumps(body).encode(), token=TOKEN)
    return st, json.loads(data)


def app_get():
    st, data = raw("GET", "/phone/v1/screens/triggers", token=TOKEN)
    return st, data


def hooks_rows():
    con = sqlite3.connect(trg.db_path())
    try:
        return con.execute("select trigger_id, digest from hooks").fetchall()
    finally:
        con.close()


def fired_count():
    con = sqlite3.connect(trg.db_path())
    try:
        return con.execute("select count(*) from firings").fetchone()[0]
    finally:
        con.close()


def reset_fired():
    con = sqlite3.connect(trg.db_path())
    con.execute("delete from firings")
    con.execute("update triggers set last_fired=null, fired_today=0, fired_day=null")
    con.commit()
    con.close()
    TALK.clear()
    hook.reset_limits()


# The editor must discover support on an empty tablet without trying a write.
st, raw_empty = app_get()
empty = json.loads(raw_empty)
ok(st == 200 and empty.get("when_kinds") == list(trg.WHEN_KINDS)
   and "webhook" in empty["when_kinds"] and "email" in empty["when_kinds"],
   "empty trigger screen advertises the event kinds supported by this tablet")
ok(not empty["triggers"] and "address" not in empty, "discovery creates no trigger or address")

print("1. Jordan makes a webhook trigger in the app; the secret is shown once")
st, rep = app_post({"action": "add", "name": "Doorbell", "when_kind": "webhook", "when": {},
                    "then_text": "someone rang the bell", "cooldown_min": 10})
ok(st == 200 and rep["ok"] is True, "add webhook -> 200")
path = rep["address"]["path"]
SECRET = path[len("/hook/v1/"):]
ok(path.startswith("/hook/v1/") and re.fullmatch(r"[A-Za-z0-9_-]{43}", SECRET) is not None,
   "the reply carries /hook/v1/<43 url-safe characters>")
TID = rep["address"]["id"]
ok(rep["triggers"][0]["when_kind"] == "webhook" and rep["triggers"][0]["status"] == "active", "it is on at once")
ok(SECRET not in json.dumps(rep["triggers"]), "the secret is not in the list part of that reply")
rows = hooks_rows()
ok(len(rows) == 1 and rows[0][1] != SECRET and re.fullmatch(r"[0-9a-f]{64}", rows[0][1]) is not None, "only a SHA-256 is stored")
import hashlib  # noqa: E402
ok(rows[0][1] == hashlib.sha256(SECRET.encode()).hexdigest(), "the stored value is the SHA-256 of the secret")
st, data = app_get()
ok(st == 200 and SECRET.encode() not in data and b'"address"' not in data, "the list screen never shows the address")

print("2. A call fires it: topic, cooldown, routine waits by name")
routines.allow_trigger("hook_routine", door="app_button")
st, body = raw("POST", path)
ok(st == 204 and body == b"", "a good call -> 204 with no content")
ok(len(TALK) == 1 and TALK[0]["topic"] == "someone rang the bell" and TALK[0]["untrusted"] is True,
   "its talk topic was queued, marked as outside text")
ok(fired_count() == 1, "one firing recorded")
st, body = raw("POST", path)
ok(st == 204 and len(TALK) == 1 and fired_count() == 1, "a second call inside the cooldown answers 204 and adds nothing")
routines.tick(time.time() + 60)
ok(len(RUNS) == 1 and RUNS[0]["name"] == "hook_routine", "the routine that waits for it ran, once")
ok(RUNS[0]["force_outside"] is True and RUNS[0]["tainted"] is True, "and the whole run counts as outside text")
routines.tick(time.time() + 120)
ok(len(RUNS) == 1, "later ticks do not run it again")

print("3. Wrong, old and tricky addresses all get the same plain 404")
other = secrets.token_urlsafe(32)
cases = [
    "/hook/v1/" + other, "/hook/v1/" + other[:-1], "/hook/v1/" + other + "A", "/hook/v1/", "/hook/v1/x",
    "/hook/v1/" + SECRET + "/", "/hook/v1/" + SECRET + "/extra", "/hook/v1/" + SECRET + "%00",
    "/hook/v1/" + SECRET + "%0a", "/hook/v1//" + SECRET, "/hook/v1/./" + SECRET, "/hook/v1/../v1/" + SECRET,
    "/hook/v1/" + SECRET.swapcase(), "/hook/v1/" + SECRET.lower(), "/hook/v1/" + SECRET + "?x=1",
    "/hook/v1/" + SECRET[:20] + "%2f" + SECRET[20:], "/hook/v1/" + SECRET + ";x", "/hook/v1/%e2%80%8b" + SECRET,
    "/hook/v1/" + SECRET + "%20", "/hook/v1/" + "%2e" * 3 + SECRET,
]
bodies = set()
statuses = set()
for p in cases:
    if p.endswith("?x=1"):
        continue   # that one is the real address with a query: it works (checked in section 8)
    st, body = raw("POST", p)
    statuses.add(st)
    bodies.add(body)
ok(statuses == {404} and len(bodies) == 1, "%d spellings of a wrong address: all 404, identical body" % (len(cases) - 1))
st, body = raw("POST", "/nope/at/all")
ok(st == 404 and body in bodies, "an unknown path elsewhere gives that same 404 body")
ok(fired_count() == 1, "none of them fired anything")

print("4. A new address replaces the old one")
reset_fired()
st, rep = app_post({"action": "new_address", "id": TID})
new_path = rep["address"]["path"]
NEW = new_path[len("/hook/v1/"):]
ok(st == 200 and NEW != SECRET and rep["address"]["id"] == TID, "new_address -> a different secret, shown once")
ok(raw("POST", path)[0] == 404 and TALK == [], "the old address now answers 404 and fires nothing")
ok(raw("POST", new_path)[0] == 204 and len(TALK) == 1, "the new one works")
ok(len(hooks_rows()) == 1, "still one stored hash")

print("5. Off means off")
reset_fired()
st, _ = app_post({"action": "off", "id": TID})
ok(raw("POST", new_path)[0] == 204 and TALK == [] and fired_count() == 0, "a switched-off trigger: 204, nothing happens")
app_post({"action": "on", "id": TID})
SWITCHES["triggers"] = False
ok(raw("POST", new_path)[0] == 204 and TALK == [] and fired_count() == 0, "triggers switched off: 204, nothing happens")
SWITCHES["triggers"] = True
SWITCHES["ctx"] = False
ok(raw("POST", new_path)[0] == 204 and TALK == [], "context switched off: 204, nothing happens")
SWITCHES["ctx"] = True
pause.note_agent_answer(time.time())
ok(raw("POST", new_path)[0] == 204 and TALK == [] and fired_count() == 0, "agents paused: 204, nothing happens")
con = sqlite3.connect(routines.db_path())
con.execute("delete from meta where key='agent_pause'")
con.commit()
con.close()
ok(raw("POST", new_path)[0] == 204 and len(TALK) == 1, "everything back on: it fires")
reset_fired()
st, _ = app_post({"action": "delete", "id": TID})
ok(raw("POST", new_path)[0] == 404 and TALK == [] and hooks_rows() == [], "a deleted trigger: 404, its hash is gone too")

print("6. Limits")
st, rep = app_post({"action": "add", "name": "Limit", "when_kind": "webhook", "when": {}, "then_text": "limit"})
lim_path = rep["address"]["path"]
LIM_ID = rep["address"]["id"]
hook.reset_limits()
codes = [raw("POST", lim_path)[0] for _ in range(12)]
ok(codes[:10] == [204] * 10 and codes[10:] == [429, 429], "10 calls a minute for one address, then 429 (%s)" % codes[9:])
ok(raw("POST", "/hook/v1/" + secrets.token_urlsafe(32))[0] == 404, "another address is not held back by it")
hook.reset_limits()
codes = [raw("POST", "/hook/v1/" + secrets.token_urlsafe(32))[0] for _ in range(63)]
ok(codes[:60] == [404] * 60 and set(codes[60:]) == {429}, "60 a minute for all unknown addresses together, then 429")
ok(raw("POST", lim_path)[0] == 204, "a real address still works while unknown ones are limited")
clock = [1000.0]
hook.CLOCK = lambda: clock[0]
hook.reset_limits()
ok([hook.allow("k", 3) for _ in range(4)] == [True, True, True, False], "the limiter counts calls")
clock[0] += 61
ok(hook.allow("k", 3) is True, "and forgets them after a minute")
hook.CLOCK = time.monotonic
hook.reset_limits()

print("7. A big body is cut off and never kept")
reset_fired()
big = b"BIGBODY" * 60000   # 420 KB
st, body = raw("POST", lim_path, {"content-type": "application/json"}, big)
ok(st == 204 and body == b"", "420 KB body -> 204")
ok(len(TALK) == 1, "it still fired once")

print("8. Only POST; nothing from the call is read, kept or logged")
reset_fired()
for m in ("GET", "PUT", "DELETE", "PATCH", "OPTIONS", "HEAD"):
    st, _ = raw(m, lim_path)
    ok(st == 405, "%s on the real address -> 405" % m)
    st2, _ = raw(m, "/hook/v1/" + other)
    ok(st2 == 405, "%s on a wrong address -> 405 too (the method is judged first, so nothing leaks)" % m)
ok(TALK == [] and fired_count() == 0, "none of those fired anything")
CANARY = "CANARYTEXT" + secrets.token_hex(6)
st, _ = raw("POST", lim_path + "?note=" + CANARY, {"x-note": CANARY, "content-type": "text/plain",
                                                   "authorization": "Bearer " + CANARY, "cookie": "a=" + CANARY},
            ("body " + CANARY).encode())
ok(st == 204 and len(TALK) == 1, "a call with a query, headers and body fires as plain 'this happened'")
ok(CANARY not in json.dumps(TALK), "none of it reached the talk topic")
server.should_exit = False
time.sleep(0.3)
found = []
for dp, _dn, fns in os.walk(TMP):
    for fn in fns:
        try:
            with open(os.path.join(dp, fn), "rb") as f:
                if CANARY.encode() in f.read():
                    found.append(fn)
        except OSError:
            pass
ok(found == [], "the call's content is in no file (databases, logs) under the data folder: %s" % found)
con = sqlite3.connect(routines.db_path())
ok(CANARY not in json.dumps(con.execute("select * from trigger_pending").fetchall()), "nor in the routine's pending table")
con.close()

print("9. The secret appears nowhere after it was first shown")
for h in handler, access:
    pass
handler.flush()
log = open(LOG_FILE, encoding="utf-8").read()
ok("/hook/v1/…" in log and "POST /hook/v1/… 204" in log, "the access log shows the path as /hook/v1/…")
secrets_seen = [SECRET, NEW, lim_path[len("/hook/v1/"):], other]
for sec in secrets_seen:
    ok(sec not in log, "access log holds no secret (%s…)" % sec[:4])
# odd spellings that decode to a hook path are also hidden, and so is the real secret inside a wrong path
raw("POST", "/%68ook/v1/" + lim_path[len("/hook/v1/"):])
raw("POST", "//hook/v1/" + lim_path[len("/hook/v1/"):])
raw("POST", "/x/HOOK/v1/" + lim_path[len("/hook/v1/"):])
raw("POST", "/hook/v1/%252e/" + lim_path[len("/hook/v1/"):])
handler.flush()
log = open(LOG_FILE, encoding="utf-8").read()
ok(lim_path[len("/hook/v1/"):] not in log, "even encoded or misplaced spellings leave the secret out of the log")
# replies after the first
st, scr = app_get()
app_post({"action": "update", "id": LIM_ID, "name": "Limit 2"})
app_post({"action": "off", "id": LIM_ID})
st3, rep3 = app_post({"action": "on", "id": LIM_ID})
lim_secret = lim_path[len("/hook/v1/"):]
ok(lim_secret.encode() not in scr and lim_secret not in json.dumps(rep3), "no later reply (list, update, off, on) holds it")
ok("address" not in rep3, "no address key in later replies")
mine = registry.my_triggers()
ok(any(t["name"] == "Limit 2" and t["when_kind"] == "webhook" for t in mine), "my_triggers lists the webhook trigger")
ok(lim_secret not in json.dumps(mine) and "digest" not in json.dumps(mine) and "hook/v1" not in json.dumps(mine),
   "my_triggers names it without the address or the hash")
dump = b""
for dp, _dn, fns in os.walk(TMP):
    for fn in fns:
        if fn == "access.log":
            continue
        try:
            with open(os.path.join(dp, fn), "rb") as f:
                dump += f.read()
        except OSError:
            pass
ok(all(sec.encode() not in dump for sec in secrets_seen + [SECRET, NEW]), "no secret in any database or file under the data folder")

print("10. Sign-in on every other route is unchanged; no spelling gets past it")
for m, p in (("POST", "/rivia/v1/mcp"), ("POST", "/hub/v1/mcp"), ("GET", "/phone/v1/screens/triggers"),
             ("POST", "/phone/v1/settings/triggers"), ("GET", "/phone/v1/ping")):
    st, _ = raw(m, p, body=b"{}" if m == "POST" else None)
    ok(st == 401, "%s %s without a token -> 401" % (m, p))
ok(raw("POST", "/phone/v1/login", body=b"junk")[0] == 400, "POST /phone/v1/login is still the one open phone path")
ok(raw("GET", "/health")[0] == 200, "/health is still open")
ok(raw("POST", "/mcp")[0] == 404, "the old /mcp door is still 404")
ok(raw("GET", "/phone/v1/screens/triggers", token=TOKEN)[0] == 200, "the app token still opens the app door")
ok(raw("POST", "/hub/v1/mcp", token=TOKEN, body=b"{}")[0] == 403, "and still not the hub")
tricks = []
for pre in ("/hook/v1", "/hook/v1/", "/hook/v1/" + lim_secret, "/hook/v1/%2e%2e", "/hook/v1/..", "/hook//v1", "/hook/v1/%2e%2e%2f",
            "/HOOK/v1", "/Hook/v1/", "//hook/v1/", "/%68ook/v1/", "/hook%2fv1/", "/hook/v1%2f", "/x/../hook/v1/"):
    for tail in ("/phone/v1/screens/triggers", "/../phone/v1/screens/triggers", "/%2e%2e/phone/v1/screens/triggers",
                 "/..%2fphone/v1/screens/triggers", "/rivia/v1/mcp", "/%2e%2e/rivia/v1/mcp", "/../hub/v1/mcp",
                 "/phone/v1/settings/triggers", "/..;/phone/v1/screens/triggers"):
        tricks.append(pre + tail)
bad = []
for p in tricks:
    for m in ("GET", "POST"):
        st, body = raw(m, p, body=b'{"action":"delete","id":%d}' % LIM_ID if m == "POST" else None)
        if st in (200, 204) and not p.startswith("/hook/v1/" + lim_secret):
            bad.append((m, p, st))
        if b'"triggers"' in body or b'"level"' in body:
            bad.append((m, p, "data"))
ok(bad == [], "%d tricked paths x GET/POST: none opens another route (%s)" % (len(tricks), bad[:3]))
ok(any(t["id"] == LIM_ID for t in trg.list_triggers()), "and none of them deleted the trigger")
# prefix must be exact: things that merely contain or resemble it go to the gate and get 401/404, never 200
for p in ("/hook", "/hook/", "/hook/v1x/" + lim_secret, "/hooks/v1/" + lim_secret, "/phone/hook/v1/" + lim_secret,
          "/rivia/v1/hook/v1/" + lim_secret, "/hub/v1/hook/v1/" + lim_secret):
    st, _ = raw("POST", p, body=b"{}")
    ok(st in (401, 404), "POST %s -> %d (not served)" % (p[:20], st))
st, _ = raw("POST", "/hook/v1/" + lim_secret, token=ADMIN)
ok(st in (204, 429), "a bearer token neither helps nor hurts on the hook path")

print("11. Only Jordan, in the app; Rivia cannot make one or see an address")
for fn, args in ((registry.add_trigger, ("W", "webhook", {}, "x", "jordan")),
                 (registry.add_trigger, ("W", "webhook", {}, "x", "rivia")),
                 (registry.suggest_trigger, ("W", "webhook", {}, "x"))):
    res = fn(*args)
    ok(res.get("ok") is False and "secret" not in json.dumps(res), "%s with webhook is refused: %s" % (fn.__name__, res.get("code")))
ok(len([t for t in trg.list_triggers() if t["name"] == "W"]) == 0, "nothing was filed")
st, _ = tapp.handle_post({"action": "new_address", "id": LIM_ID}, door="chat")
ok(st == 403, "new_address from any door but the app is refused")
st, _ = tapp.handle_post({"action": "add", "name": "W", "when_kind": "webhook", "when": {}, "then_text": "x"}, door="rivia")
ok(st == 403, "so is add")
tool_names = {t.name for t in registry.REGISTRY}
ok(not any("hook" in n or "address" in n for n in tool_names), "Rivia has no tool with hook or address in its name")
st, rep = app_post({"action": "add", "name": "W2", "when_kind": "webhook", "when": {"x": 1}, "then_text": "x"})
ok(st == 400, "a webhook takes no settings")
st, rep = app_post({"action": "update", "id": LIM_ID, "when_kind": "time", "when": {"days": ["mon"], "at": "10:00"}})
ok(st == 400, "a webhook can't be turned into another kind (its address would be orphaned)")
st, rep = app_post({"action": "new_address", "id": 99999})
ok(st == 404, "new_address for nothing -> 404")
st, rep = app_post({"action": "add", "name": "T", "when_kind": "time", "when": {"days": ["mon"], "at": "10:00"}, "then_text": "t"})
tid_time = rep["triggers"][-1]["id"]
st, rep = app_post({"action": "new_address", "id": tid_time})
ok(st == 404 and "address" not in rep, "new_address on a trigger that is not a webhook -> 404")

print("12. An older triggers.db is rebuilt, keeping its rows")
old = os.path.join(TMP, "oldtest")
os.makedirs(os.path.join(old, "context"))
con = sqlite3.connect(os.path.join(old, "context", "triggers.db"))
con.executescript("""create table triggers(id integer primary key, name text not null check(length(name) between 1 and 60),
 when_kind text not null check(when_kind in ('time','change','arrive','leave','wifi','motion','email')), "when" text not null,
 then_kind text not null default 'talk' check(then_kind in ('talk')), then_text text not null check(length(then_text) between 1 and 200),
 author text not null check(author in ('jordan','rivia')), status text not null check(status in ('active','suggested','off','declined')),
 cooldown_s integer not null check(cooldown_s >= 600), last_fired real, fired_today integer not null default 0, fired_day text,
 created_at real not null, armed_at real not null);
 insert into triggers(name, when_kind, "when", then_text, author, status, cooldown_s, created_at, armed_at)
 values('Old one','time','{"at":"10:00","days":["mon"]}','hi','jordan','active',3600,1,1);""")
con.commit()
con.close()
real_db_path = trg.db_path
trg.db_path = lambda: os.path.join(old, "context", "triggers.db")
import rivia_store  # noqa: E402
_orig_connect = rivia_store.connect
rivia_store.connect = lambda name, schema: _orig_connect_path(trg.db_path(), schema)


def _orig_connect_path(path, schema):
    c = sqlite3.connect(path, timeout=5, isolation_level=None)
    c.executescript(schema)
    return c


try:
    made = trg.add("Hooked", "webhook", {}, "ring", now=time.time())
    names = [t["name"] for t in trg.list_triggers()]
    ok(names == ["Old one", "Hooked"] and made.get("secret"), "the old row is kept and a webhook can now be added")
finally:
    rivia_store.connect = _orig_connect
    trg.db_path = real_db_path
    trg.load_hooks()

print("13. Tool texts: email triggers are named; the self-description still fits")
descs = {e.name: e.description for e in registry.REGISTRY}
if not descs:
    import inspect
    src = inspect.getsource(registry)
    descs = {"add_trigger": src, "suggest_trigger": src}
ok("'email'" in descs["add_trigger"] and "important mail" in descs["add_trigger"], "add_trigger names email triggers")
ok("'email'" in descs["suggest_trigger"] and "important mail" in descs["suggest_trigger"], "suggest_trigger names email triggers")


print("14. Review fixes (Codex, T198)")
reset_fired()
# make sure no other trigger is left to confuse the counts
for t in trg.list_triggers():
    trg.delete(t["id"])
trg.load_hooks()
from datetime import datetime  # noqa: E402
import rivia_time as rtime  # noqa: E402
st, rep = app_post({"action": "add", "name": "Fix", "when_kind": "webhook", "when": {}, "then_text": "fix topic", "cooldown_min": 10})
fix_path, FID = rep["address"]["path"], rep["address"]["id"]
now_ny = rtime.dt(time.time())
hhmm = "%02d:%02d" % (now_ny.hour, now_ny.minute)
trg.add("Clock", "time", {"days": list(trg.DAYS), "at": hhmm}, "clock topic", now=time.time() - 3600)
app_post({"action": "off", "id": FID})
ok(raw("POST", fix_path)[0] == 204 and TALK == [], "1. a call to a switched-off webhook fires nothing, not even a time trigger that is due")
app_post({"action": "on", "id": FID})
ok(raw("POST", fix_path)[0] == 204, "1. the call to the on webhook")
ok([t["topic"] for t in TALK] == ["fix topic"], "1. only the webhook's own topic was queued (%s)" % [t["topic"] for t in TALK])
clock_row = [t for t in trg.list_triggers() if t["name"] == "Clock"][0]
ok(clock_row["last_fired"] is None, "1. the due time trigger waits for the normal tick")
trg.evaluate({}, None, time.time())
ok(any(t["topic"] == "clock topic" and t["untrusted"] is False for t in TALK), "1. and the tick still fires it, as ordinary work")

reset_fired()
opens = []
_real_open = trg._open


def _counting_open():
    opens.append(1)
    return _real_open()


trg._open = _counting_open
codes = [raw("POST", "/hook/v1/" + secrets.token_urlsafe(32))[0] for _ in range(70)]
trg._open = _real_open
ok(opens == [] and codes[:60] == [404] * 60 and set(codes[60:]) == {429}, "2. 70 unknown calls (404s then 429s) opened the database 0 times (%d)" % len(opens))
reset_fired()
ok(hook.allow("x", 1) and True, "2. limiter still works")
hook.reset_limits()

# 3. a stale match fires nothing: rotated address, deleted trigger, reused id
trg.delete(clock_row["id"])   # so the webhook is the highest id and SQLite reuses it
st, rep = app_post({"action": "new_address", "id": FID})
old_digest = hashlib.sha256(fix_path[len("/hook/v1/"):].encode()).hexdigest()
fix_path2 = rep["address"]["path"]
trg.on_hook(FID, old_digest)
ok(TALK == [] and fired_count() == 0, "3. an in-flight match on a rotated-out address fires nothing")
new_digest = hashlib.sha256(fix_path2[len("/hook/v1/"):].encode()).hexdigest()
app_post({"action": "delete", "id": FID})
st, rep = app_post({"action": "add", "name": "Reused", "when_kind": "webhook", "when": {}, "then_text": "reused", "cooldown_min": 10})
reuse_path, RID = rep["address"]["path"], rep["address"]["id"]
ok(RID == FID, "3. (the new trigger really reuses the deleted id: %s)" % RID)
trg.on_hook(FID, new_digest)
ok(TALK == [] and fired_count() == 0, "3. a reused id with the old address hash fires nothing")
ok(raw("POST", fix_path2)[0] == 404, "3. the deleted trigger's address answers 404")
ok(raw("POST", reuse_path)[0] == 204 and len(TALK) == 1, "3. the replacement fires only with its own address")

# 5. the limit is per address
hook.reset_limits()
codes = [raw("POST", reuse_path)[0] for _ in range(11)]
ok(codes[-1] == 429, "5. the old address is over its limit")
st, rep = app_post({"action": "new_address", "id": RID})
ok(raw("POST", rep["address"]["path"])[0] == 204, "5. a new address starts with a fresh limit")

# 4. the real server (no WebSockets) never logs a handshake path or query
import subprocess  # noqa: E402
sub_tmp = tempfile.mkdtemp()
sub_dot = os.path.join(sub_tmp, "dot")
os.makedirs(sub_dot, mode=0o700)
with socket.socket() as s2:
    s2.bind(("127.0.0.1", 0))
    sport = s2.getsockname()[1]
env = dict(os.environ, HOME=sub_tmp, RIVIA_DIR=sub_tmp, RIVIA_HOME=sub_tmp, RIVIA_DOTDIR=sub_dot,
           RIVIA_DB=os.path.join(sub_tmp, "auth.db"), RIVIA_ADMIN_TOKEN_PATH=os.path.join(sub_tmp, "admin.token"),
           RIVIA_JWT_KEY=secrets.token_hex(32), RIVIA_SIGNIN_CHECK="0", RIVIA_ROUTINES="0", RIVIA_DREAM="0",
           RIVIA_HISTORY="0")
tablet = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
proc = subprocess.Popen([sys.executable, os.path.join(tablet, "rivia_server.py"), "--port", str(sport)], cwd=tablet, env=env,
                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
try:
    up = False
    for _ in range(200):
        try:
            c = http.client.HTTPConnection("127.0.0.1", sport, timeout=2)
            c.request("GET", "/health")
            up = c.getresponse().status == 200
            c.close()
            if up:
                break
        except OSError:
            time.sleep(0.2)
    ok(up, "4. the real server started")
    sec4 = secrets.token_urlsafe(32)
    can4 = "QUERYCANARY" + secrets.token_hex(4)
    for path4 in ("/hook/v1/%s?q=%s" % (sec4, can4), "/x/hook/v1/%s?q=%s" % (sec4, can4)):
        with socket.create_connection(("127.0.0.1", sport), timeout=5) as sk:
            sk.sendall(("GET %s HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                        "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\nSec-WebSocket-Version: 13\r\n\r\n" % path4).encode())
            sk.settimeout(3)
            try:
                sk.recv(4096)
            except OSError:
                pass
    raw_c = http.client.HTTPConnection("127.0.0.1", sport, timeout=5)
    raw_c.request("POST", "/hook/v1/" + sec4 + "?q=" + can4, body=b"x")
    raw_c.getresponse().read()
    raw_c.close()
    time.sleep(0.5)
finally:
    proc.terminate()
    try:
        out4 = proc.communicate(timeout=15)[0].decode("utf-8", "replace")
    except subprocess.TimeoutExpired:
        proc.kill()
        out4 = proc.communicate()[0].decode("utf-8", "replace")
ok("rivia server starting" in out4, "4. read the real server's output (%d bytes)" % len(out4))
ok(sec4 not in out4 and can4 not in out4, "4. neither the address nor the query is in it, even after upgrade requests")
ok("/hook/v1/…" in out4, "4. the hook path shows only as /hook/v1/…")

server.should_exit = True
print("\n%d checks, %d failed" % (CHECKS, FAILED))
sys.exit(1 if FAILED else 0)
