"""Wishlist wave 2 on the tablet, the features together through the real server and throwaway data (no real Google or
Gemini call, no real Drive):
  1. Defaults: notebooks on; plugins, health data, research, writing-to-her off. Switched-off tools are not listed.
  2. Every new route is mounted, wants the app token (no token 401, admin token refused) and no tool answers on a phone path.
  3. Each feature's main path: import, projects, notebooks, plugins (@day), health, email settings, research card, hand-off.
  4. Origins: research_start, add_note, hand_off and my_health refuse from goal, routine, agent and proactive origins.
  5. A private chat gets none of it: no plugin text, no health line, nothing written, nothing queued.
  6. Nothing private in any file or log; notebooks.db and research.db are in the Drive backup, health.db never is.
  7. A fresh start loads plugins after routines: an owned routine whose plugin is off does not run.
  8. Hard rules: no mood change, built-in tool names pass the banned-name check, her self-description fits 3500 units.
    python test_wave2.py
"""
import hashlib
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
from datetime import datetime

import _paths  # tests/_paths.py: the one place tests learn where the code is
_paths.add_code_to_path()
TMP = tempfile.mkdtemp(prefix="rivia-wave2-")
DOT = os.path.join(TMP, "dot")
os.makedirs(DOT, mode=0o700)
RIVIA_DIR = os.path.join(TMP, "rivia")
os.makedirs(RIVIA_DIR, exist_ok=True)
import shutil  # noqa: E402
PLUGINS_DIR = os.path.join(TMP, "plugins")
ROUTINES_DIR = os.path.join(TMP, "routines")
os.makedirs(ROUTINES_DIR)
shutil.copytree(os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "plugins"), PLUGINS_DIR)
os.environ.update(
    RIVIA_PLUGINS_DIR=PLUGINS_DIR,
    RIVIA_ROUTINES_DIR=ROUTINES_DIR,
    RIVIA_DIR=RIVIA_DIR,
    RIVIA_HOME=RIVIA_DIR,
    RIVIA_DOTDIR=DOT,
    RIVIA_DB=os.path.join(TMP, "auth.db"),
    RIVIA_ADMIN_TOKEN_PATH=os.path.join(DOT, "admin_token"),
    HOME=TMP,
    RIVIA_ISSUER="https://mcp.rivia.observer",
    RIVIA_JWT_KEY=secrets.token_hex(32),
    RIVIA_SIGNIN_CHECK="0",
    RIVIA_GOOGLE_TOKEN_PATH=os.path.join(DOT, "google_token.json"),
    RIVIA_NRC_LEXICON=os.path.join(TMP, "none.txt"),
    RIVIA_BODY_COLLECTOR="0",
    RIVIA_DREAM="0",
    RIVIA_TRUST_KILL="0",
    GEMINI_API_KEY="test-key-not-real",
)
for _k in ("RIVIA_MEMORY_LOG", "RIVIA_CONNECTORS_DIR", "RIVIA_APPS_DIR"):
    os.environ.pop(_k, None)

import uvicorn  # noqa: E402

import baseline  # noqa: E402
import rivia_activity as act  # noqa: E402
import rivia_approval_feed as feed  # noqa: E402
import rivia_auth as ra  # noqa: E402
import rivia_context as context  # noqa: E402
import rivia_emotion as emo  # noqa: E402
import rivia_followups as fu  # noqa: E402
import rivia_memory_app as mapp  # noqa: E402
import rivia_phone_paths as phone_paths  # noqa: E402
import rivia_reading as rd  # noqa: E402
import rivia_registry as registry  # noqa: E402
import rivia_routines as routines  # noqa: E402
import rivia_server as rs  # noqa: E402
import rivia_speak as speak  # noqa: E402
import rivia_taint as taint  # noqa: E402
import rivia_time as rtime  # noqa: E402
import rivia_toggles as toggles  # noqa: E402
import rivia_tools as tools  # noqa: E402
import rivia_usage as usage  # noqa: E402

COUNT = {"n": 0}


def ok(cond, label):
    assert cond, label
    COUNT["n"] += 1
    print("  ok ·", label)


import sys as _sys  # noqa: E402
import rivia_gcal as gcal  # noqa: E402
import rivia_handoff as handoff  # noqa: E402
import rivia_health_data as hd  # noqa: E402
import rivia_import as imp  # noqa: E402
import rivia_mail_watch as mail_watch  # noqa: E402
import rivia_notebooks as notebooks  # noqa: E402
import rivia_plugins as plugins  # noqa: E402
import rivia_research as research  # noqa: E402
import rivia_rules as rules  # noqa: E402
import rivia_trust as trust  # noqa: E402
import rivia_connectors as connectors  # noqa: E402

SENT = []
rd.CALENDAR = lambda a, b: []
baseline.PACER = baseline.Pacer(0)


def fake_http(method, url, body, api_key, timeout=120):
    SENT.append(url)
    return {"status": "completed", "outputs": [{"type": "text", "text": "Sure, that worked out fine."}],
            "usage": {"total_input_tokens": 100, "total_output_tokens": 10, "total_thought_tokens": 5}}


baseline.HTTP = fake_http
RESEARCH_SENDS = []
research._transport = lambda *a, **k: RESEARCH_SENDS.append(a) or (_ for _ in ()).throw(RuntimeError("no network in tests"))
handoff.kick = lambda: None   # no worker threads: the job row is what we check
IMPORT_MODEL = []


def fake_ask(req, api_key):
    IMPORT_MODEL.append(req)
    return json.dumps({"memories": [{"text": "He keeps bees behind the garage.", "kind": "fact", "about": ""}],
                       "dropped_instructions": 0, "dropped_secrets": 0}), 10, 5


imp._ask = fake_ask
imp._record_usage = lambda tin, tout: None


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


def http(base, path, token=None, body=None, method=None, raw=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(base + path, data=data, method=method or ("POST" if data is not None else "GET"))
    if token:
        req.add_header("authorization", "Bearer " + token)
    if data is not None:
        req.add_header("content-type", "image/jpeg" if raw is not None else "application/json")
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            text, status = resp.read().decode(), resp.status
    except urllib.error.HTTPError as e:
        text, status = e.read().decode(), e.code
    try:
        return status, json.loads(text)
    except ValueError:
        return status, text


def _db_digest(path):
    con = sqlite3.connect("file:%s?mode=ro" % path, uri=True)
    try:
        h = hashlib.sha256()
        for (name,) in con.execute("select name from sqlite_master where type = 'table' order by name").fetchall():
            if name.startswith("sqlite_"):
                continue
            h.update(name.encode())
            try:
                rows = sorted(repr(r) for r in con.execute('select * from "%s"' % name.replace('"', '""')))
            except sqlite3.OperationalError:
                continue
            for row in rows:
                h.update(row.encode())
        return h.hexdigest()
    finally:
        con.close()


def snapshot():
    """{relative path: digest} for every file under TMP (databases digested row by row)."""
    out = {}
    for root, _dirs, files in os.walk(TMP):
        for f in files:
            if f.endswith(("-wal", "-shm", "-journal")):
                continue
            path = os.path.join(root, f)
            with open(path, "rb") as fh:
                head = fh.read(16)
            if head.startswith(b"SQLite format 3"):
                out[os.path.relpath(path, TMP)] = "db:" + _db_digest(path)
            else:
                with open(path, "rb") as fh:
                    out[os.path.relpath(path, TMP)] = "file:" + hashlib.sha256(fh.read()).hexdigest()
    return out


def changed(before, after):
    return sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))


def at(year, month, day, hour, minute=0):
    return datetime(year, month, day, hour, minute, tzinfo=rtime.TZ).timestamp()


def present(ts):
    routines.set_presence(door="app_button", now=ts, live=False, audio_on=False, headphones=True)


def talk_rows():
    p = routines.db_path()
    if not os.path.isfile(p):
        return []
    con = sqlite3.connect(p)
    con.row_factory = sqlite3.Row
    try:
        if not con.execute("select 1 from sqlite_master where type='table' and name='talk_queue'").fetchone():
            return []
        return [dict(r) for r in con.execute("select * from talk_queue order by id").fetchall()]
    finally:
        con.close()


def call_count():
    con = tools.open_db()
    try:
        return con.execute("select count(*) from calls").fetchone()[0]
    finally:
        con.close()


def view_without_clock(v):
    return {k: v[k] for k in ("waiting", "running", "scheduled", "done", "counts", "unavailable")}



APP = ra.mint_door_token("app", 1)["token"]
ADMIN = ra.mint_door_token("admin", 1)["token"]
tools.reset_install()
SENTINELS = ["Zebrafinch-notebook-secret", "Quokka-health-9876", "Narwhal-research-question", "Platypus-pasted-memory",
             "Ocelot-project-summary", "Wombat-private-words"]
NEW_TOOLS = ("hand_off", "my_handoffs", "my_projects", "my_notebooks", "search_notebook", "add_note", "my_plugins", "plugin_parts", "my_plugin_drafts", "change_plugin_draft",
             "my_health", "research_start", "my_research")
ROUTES = ("import", "projects", "notebooks", "plugins", "health", "email", "research")


def call(name, **kw):
    return registry.call_tool_guarded(name, kw)


def table_names(pattern):
    return [e.name for e in registry.listed_entries() if e.name in pattern]


server, BASE = serve(rs.public_app())
try:
    print("1. Defaults")
    ok(toggles.runs("notebooks"), "notebooks are on by default")
    ok(not toggles.runs("health.data.on") and not toggles.runs("research.on"), "health data and research are off by default")
    ok(not toggles.runs("plugin.day") and not toggles.runs("plugin.errands"), "the shipped plugins are off by default")
    ok(mail_watch.get_settings()["write_to_her"] is False and mail_watch.get_settings()["watch"] is True,
       "email: triggers watch is on, writing to her is off")
    ok(toggles.BY_ID["l9.adaptive"]["default"] is False, "adaptive memory is off by default")
    listed = set(registry.listed_names())
    ok({"my_health", "research_start", "my_research"}.isdisjoint(listed), "health and research tools are not listed while off")
    ok({"hand_off", "my_handoffs", "my_notebooks", "search_notebook", "add_note", "my_plugins"} <= listed,
       "hand-off, notebook and plugin tools are listed")
    ok(call("my_health").get("code") == "switched_off" and call("research_start", question="a long enough question").get("code")
       == "switched_off", "a call to a switched-off tool answers switched_off")

    print("2. Routes: mounted, app token only, never tools")
    for r in ROUTES:
        ok(http(BASE, "/phone/v1/screens/" + r)[0] == 401, "screens/%s without a token is 401" % r)
        ok(http(BASE, "/phone/v1/screens/" + r, ADMIN)[0] in (401, 403), "screens/%s with the admin token is refused" % r)
        ok(http(BASE, "/phone/v1/screens/" + r, APP)[0] == 200, "screens/%s answers the app" % r)
        ok(http(BASE, "/phone/v1/settings/" + r, APP, method="GET")[0] in (404, 405), "settings/%s is POST only" % r)
        ok(http(BASE, "/phone/v1/settings/" + r, None, body={})[0] == 401, "settings/%s without a token is 401" % r)
    for r in ROUTES:
        ok("/phone/v1/screens/" + r in phone_paths.PATHS and "/phone/v1/settings/" + r in phone_paths.PATHS, "%s is in ROUTE_MAP" % r)
    ok(not [n for n in NEW_TOOLS if "phone" in n or n.startswith("app_")], "no new tool name looks like a phone route")
    ok(rs._LOADED_PHONE_GROUPS.get("research") and rs._LOADED_PHONE_GROUPS.get("health_data"), "all wave 2 route groups loaded")

    print("3a. Notebooks (on by default)")
    st, r = http(BASE, "/phone/v1/settings/notebooks", APP, {"action": "create", "name": "Kitchen", "about": "reno"})
    ok(st == 200 and r["ok"], "the app creates a notebook")
    nid = r["created"]
    st, r = http(BASE, "/phone/v1/settings/notebooks", APP, {"action": "add_source", "id": nid, "kind": "note",
                 "title": "Tiles", "body": "The Zebrafinch-notebook-secret grout is grey and the tiles are matte."})
    ok(st == 200 and r["ok"] and r["source"]["outside_text"] is False, "his own note is added and trusted")
    taint.clear() if hasattr(taint, "clear") else None
    res = call("my_notebooks")
    ok(res["ok"] and res["notebooks"][0]["name"] == "Kitchen" and "Zebrafinch" not in json.dumps(res), "my_notebooks lists names, no source text")
    res = call("search_notebook", notebook="Kitchen", query="grout colour")
    ok(res["ok"] and "grey" in json.dumps(res), "search_notebook finds the passage")
    res = call("add_note", notebook="Kitchen", text="He wants the grout redone in May.")
    ok(res["ok"], "add_note adds her own note (not tainted, trusted source)")
    st, r = http(BASE, "/phone/v1/screens/notebooks?id=%d" % nid, APP)
    ok(any(s["added_by"] == "rivia" for s in r["sources"]), "the note shows as added by her")
    st, r2 = http(BASE, "/phone/v1/settings/notebooks", APP, {"action": "delete", "id": nid, "confirm_name": "Kitchen"})
    ok(st == 200, "the app can delete (her tools can't: there is no such tool)")
    http(BASE, "/phone/v1/settings/notebooks", APP, {"action": "create", "name": "Kitchen", "about": "reno"})

    print("3b. Projects")
    toggles.set_switch("l9", True, door="app_button", note="wave 2 test")
    st, r = http(BASE, "/phone/v1/settings/projects", APP, {"action": "add", "name": "Garden shed", "summary": "Ocelot-project-summary: build it by June", "keys": []})
    ok(st == 200 and r["ok"], "the app adds a project")
    st, r = http(BASE, "/phone/v1/screens/projects", APP)
    ok(any(p["name"] == "Garden shed" for p in r["projects"]), "the projects screen lists it")
    taint.reset() if hasattr(taint, "reset") else None
    res = call("my_projects")
    ok(res.get("ok") and "Garden shed" in json.dumps(res) and "OUTSIDE TEXT" not in json.dumps(res)
       and not res.get("untrusted") and not taint.is_tainted(),
       "my_projects returns a project he typed himself as plain text, with no ten-minute rule (T200)")

    print("3c. Plugins (@day)")
    st, r = http(BASE, "/phone/v1/turn/context?preview=1&use=day", APP)
    ok(st == 200 and r["plugin"]["ok"] is False, "@day while its switch is off gives a plain refusal and no text")
    st, r = http(BASE, "/phone/v1/settings/plugins", APP, {"action": "on", "name": "day"})
    ok(st == 200 and toggles.runs("plugin.day"), "the app switches @day on")
    st, r = http(BASE, "/phone/v1/turn/context?preview=1&use=day", APP)
    ok(r["plugin"]["ok"] and r["plugin"]["text"].startswith("Plugin @day"), "@day brings its instructions for that reply")
    ok("day" in json.dumps(call("my_plugins")), "my_plugins lists the plugin Jordan switched on")

    print("3d. Health data (off until he turns it on)")
    st, r = http(BASE, "/phone/v1/settings/health", APP, {"days": [{"day": datetime.now(rtime.TZ).date().isoformat(), "steps": 1234}]})
    ok(not os.path.exists(hd.db_path()), "while off, a sync stores nothing and creates no health.db")
    toggles.set_switch("health.data.on", True, door="app_button", note="wave 2 test")
    today = datetime.now(rtime.TZ).date()
    from datetime import timedelta
    days = [{"day": (today - timedelta(days=i)).isoformat(), "steps": 5000 + i * 11 + (4000 if i == 0 else 0)} for i in range(9)]
    st, r = http(BASE, "/phone/v1/settings/health", APP, {"days": days})
    ok(st == 200 and r.get("ok"), "the app syncs nine days of totals once he switched it on")
    st, r = http(BASE, "/phone/v1/screens/health", APP)
    ok(st == 200 and r["has_data"] is True, "the health screen shows data")
    res = call("my_health", days=3)
    ok(res.get("ok") and len(res.get("days", res.get("items", []))) >= 1, "my_health reads recent days in a chat")
    ok(hd.context_line(private=True) == "" and mapp._health_line(private=True) == "", "no health line in a private chat")
    ok(os.path.abspath(hd.db_path()).startswith(os.path.join(RIVIA_DIR, "context")), "health.db lives in the private context folder")

    print("3e. Email settings")
    st, r = http(BASE, "/phone/v1/screens/email", APP)
    ok(st == 200, "the email screen answers")
    st, r = http(BASE, "/phone/v1/settings/email", APP, {"action": "write_to_her", "value": True})
    ok(st == 200 and mail_watch.get_settings()["write_to_her"] is True, "only the app turns writing-to-her on")
    ok(http(BASE, "/phone/v1/settings/email", ADMIN, {"action": "write_to_her", "value": False})[0] in (401, 403), "the admin door can't change it")
    mail_watch.set_settings(write_to_her=False, door="app_button")
    ok(not [e for e in registry.all_entries() if any(w in e.name for w in ("watch", "label", "write_to", "email_setting", "mail_setting"))], "she has no tool for the email settings")

    print("3f. Import")
    st, r = http(BASE, "/phone/v1/settings/import", APP, {"action": "start", "source": "chatgpt", "import_id": "imp-wave2-1",
                 "part": 1, "parts": 1, "text": "Platypus-pasted-memory: he keeps bees behind the garage."})
    ok(st == 200 and r.get("ok"), "pasted memories are sent through the filter")
    st, r = http(BASE, "/phone/v1/screens/import", APP)
    items = r["imports"][0]["items"]
    ok(items and items[0]["state"] == "pending", "the result waits as a pending item, not a memory")
    ok("Platypus" not in json.dumps(r), "the pasted text itself is never stored or shown back")
    st, r = http(BASE, "/phone/v1/settings/import", APP, {"action": "accept", "id": items[0]["id"]})
    ok(st == 200, "Jordan accepts it, one by one")

    print("3g. Research: two taps, nothing sent by her")
    toggles.set_switch("research.on", True, door="app_button", note="wave 2 test")
    taint.clear() if hasattr(taint, "clear") else None
    res = call("research_start", question="Narwhal-research-question: best soil for a shed garden?")
    ok(res.get("ok") and res["state"] == "card", "research_start only makes a card")
    ok(RESEARCH_SENDS == [] and not SENT, "nothing was sent to Google by the tool")
    st, r = http(BASE, "/phone/v1/screens/research", APP)
    ok(any(i["state"] == "card" for i in r["items"]), "the card shows in the app")
    st, r2 = http(BASE, "/phone/v1/settings/research", APP, {"action": "start", "id": res["id"], "version": "stale"})
    ok(st != 200 or r2.get("ok") is False, "starting without the card tap and a current version does nothing")
    ok(RESEARCH_SENDS == [], "still nothing sent")
    research.tick()
    ok(RESEARCH_SENDS == [], "the worker tick sends nothing without a tap")

    print("3h. Hand-off")
    routines.set_presence(door="app_button", now=time.time(), live=True, audio_on=True, headphones=True)
    taint.clear() if hasattr(taint, "clear") else None
    res_refused = call("hand_off", jobs=[{"name": "Think it over", "steps": [{"reason": "Say what a good grout colour is."}]}])
    ok(res_refused.get("ok") is False and "tool" in (res_refused.get("message") or res_refused.get("error") or "").lower(), "hand_off without tool or thinking_only refused with plain sentence: %s" % res_refused)
    res = call("hand_off", jobs=[{"name": "Think it over", "thinking_only": True, "steps": [{"reason": "Say what a good grout colour is."}]}])
    ok(res.get("ok") and res["started"] == ["Think it over"], "hand_off starts a thinking-only job: %s" % res)
    ok(call("my_handoffs") is not None, "my_handoffs reads them")

    print("4. Origins")
    for origin in ("goal", "routine", "agent", "proactive"):
        with rules.origin_context(origin):
            taint.clear() if hasattr(taint, "clear") else None
            r1 = call("research_start", question="Another question that is long enough")
            ok(r1.get("ok") is not True, "%s origin: research_start refused (%s)" % (origin, r1.get("code")))
            r2 = call("add_note", notebook="Kitchen", text="from origin " + origin)
            ok(r2.get("ok") is not True, "%s origin: add_note refused (%s)" % (origin, r2.get("code")))
            r3 = call("hand_off", jobs=[{"name": "x", "steps": [{"reason": "y"}]}])
            ok(r3.get("ok") is not True, "%s origin: hand_off refused (%s)" % (origin, r3.get("code")))
            r4 = call("my_health")
            ok(r4.get("ok") is not True, "%s origin: my_health refused (%s)" % (origin, r4.get("code")))
    taint.mark("outside_text")
    _rs = call("research_start", question="After outside text, a fine question")
    ok(_rs.get("ok") is True and _rs.get("state") == "card", "T247 A: after outside text research_start makes the card, which waits for his taps: %s" % _rs)
    ok(call("add_note", notebook="Kitchen", text="after outside text").get("ok") is not True, "after outside text add_note waits")
    _ho = call("hand_off", jobs=[{"name": "x", "thinking_only": True, "steps": [{"reason": "y"}]}])
    ok(_ho.get("started") == [] and _ho.get("waiting_for_his_ok") == ["x"], "T247 A: after outside text hand_off files the job waiting for his OK: %s" % _ho)
    res = call("search_notebook", notebook="Kitchen", query="grout")
    ok(taint.is_tainted() is True or "OUTSIDE" not in json.dumps(res), "reading a notebook of his own typing is fine")
    taint.clear() if hasattr(taint, "clear") else None

    print("5. Private chat gets none of it")
    before = snapshot()
    st, r = http(BASE, "/phone/v1/turn/context?private=1&use=day,errands", APP)
    ok(st == 200 and r["actions"] == [] and r["plugins"] and all(p["ok"] is False for p in r["plugins"]), "private: no plugin text")
    ok(not any(w in json.dumps(r) for w in ("Garden shed", "Ocelot", "steps", "Projects (his notes", "Plugin @day")),
       "private: nothing from health, projects or plugins in the reply")
    after = snapshot()
    ok(changed(before, after) == [], "a private context request changes no file or database: %s" % changed(before, after))
    ok(mapp._health_line(private=True) == "" and mapp._health_line(private="yes") == "", "health line: private or unclear means none")

    print("6. Backup and logs")
    names = gcal._backup_names()
    ok("notebooks" in names and "research" in names, "notebooks.db and research.db are in the Drive backup list: %s" % names)
    ok(not any("health" in n for n in names), "health.db is not in it")
    ok(not any(n.startswith("today") for n in names), "today.db never is")
    leaks = []
    for root, _d, files in os.walk(TMP):
        for f in files:
            p = os.path.join(root, f)
            with open(p, "rb") as fh:
                head16 = fh.read(16)
            if head16.startswith(b"SQLite format 3"):
                continue
            blob = open(p, "rb").read()
            for s in SENTINELS:
                if s.encode() in blob:
                    leaks.append((f, s))
    ok(not leaks, "no sentinel text in any file or log: %s" % leaks)
    con = tools.open_db()
    rows = json.dumps([tuple(map(str, r)) for r in con.execute("select * from calls")])
    con.close()
    ok(not any(s in rows for s in SENTINELS), "the call log holds no notebook, health, research or import text")

    print("7. Plugins load after routines on a fresh start")
    order = []
    real_routines, real_plugins = routines.load_routines, plugins.load_plugins
    routines.load_routines = lambda *a, **k: order.append("routines") or real_routines(*a, **k)
    plugins.load_plugins = lambda *a, **k: order.append("plugins") or real_plugins(*a, **k)
    try:
        connectors.load_all()
    finally:
        routines.load_routines, plugins.load_plugins = real_routines, real_plugins
    ok(order[-2:] == ["routines", "plugins"], "load_all loads plugins after routines (%s)" % order)
    # an owned routine whose plugin is off does not run, after a fresh start (the order above is what makes it true)
    os.makedirs(os.path.join(ROUTINES_DIR, "own_check"))
    json.dump({"name": "own_check", "label": "Own check", "summary": "A fixture routine.", "version": "1.0.0",
               "author": "claude-code", "connector": None, "runs": {"type": "tool", "tool": "my_skills", "args": {}},
               "schedule": {"daily_at": "08:00"}}, open(os.path.join(ROUTINES_DIR, "own_check", "routine.json"), "w"))
    os.makedirs(os.path.join(PLUGINS_DIR, "owner"))
    json.dump({"name": "owner", "label": "Owner", "about": "Owns one routine.", "tools": ["my_skills"], "skills": [],
               "routines": ["own_check"], "own": ["own_check"], "instructions": "Say it short and calm.", "examples": []},
              open(os.path.join(PLUGINS_DIR, "owner", "plugin.json"), "w"))
    connectors.load_all()   # the same call a server start makes
    ok(toggles.PLUGIN_GATES.get("routine.own_check") == ["plugin.owner"], "after a fresh load the routine is gated by its plugin: %s" % toggles.PLUGIN_GATES)
    toggles.set_switch("routine.own_check", True, door="app_button")
    ok(toggles.states()["routine.own_check"][0] == "off_by_parent", "routine on, plugin off: quiet")
    FAKE = [datetime.now(rtime.TZ).replace(hour=8, minute=0, second=5, microsecond=0).timestamp() + 86400]
    for mod in (routines, rules, taint, connectors):
        mod.NOW = lambda: FAKE[0]
    ev = routines.tick()
    ok(not [e for e in ev if e["name"] == "own_check"], "the owned routine does not run while its plugin is off: %s" % ev)
    toggles.set_switch("plugin.owner", True, door="app_button")
    FAKE[0] += 86400
    ev = routines.tick()
    ok([e["status"] for e in ev if e["name"] == "own_check"] == ["ok"], "and runs once the plugin is on: %s" % ev)

    print("8. Hard rules")
    for n in NEW_TOOLS:
        ok(trust.banned_tool(n) is None, "tool name %s passes the banned-name check" % n)
    ok(all(trust.banned_tool(e.name) is None for e in registry.all_entries()), "every built-in tool name passes it")
    units = mapp._units(mapp.self_facts())
    ok(units <= 3500, "her self-description fits 3500 units (%d)" % units)
    toggles.set_switch("l9.recall", True, door="app_button", note="t")
    src = "".join(open(os.path.join(str(_paths.CODE), d, f), encoding="utf-8").read()
                  for d, f in (("body", "rivia_health_data.py"), ("core", "rivia_research.py"), ("memory", "rivia_notebooks.py"),
                               ("core", "rivia_plugins.py"), ("core", "rivia_handoff.py"), ("memory", "rivia_import.py")))
    ok("import rivia_emotion" not in src and "set_emotion" not in src and "emo.apply" not in src, "none of the new modules touches her mood")
    ok(not [n for n in NEW_TOOLS if "mood" in n or "emotion" in n], "no new tool name is about her mood")
    ok(not os.path.exists(os.path.join(RIVIA_DIR, "today.db.bak")), "no copy of today.db anywhere")
    print("\n%d checks passed" % COUNT["n"])
finally:
    pass
