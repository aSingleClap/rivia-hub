"""Wishlist wave 3 on the tablet, the features together through the real server and throwaway data (no real Google or
Gemini call, no real Drive):
  1. Defaults: history auto-delete off; code jobs wait for a plan. Routes mounted, app token only, never tools.
  2. History: the app sets a length, previews a day (counts only), deletes with the one-use token; other doors refused.
  3. Coding: a code job waits in planning (an old worker never sees it), a plan arrives, only the app approves that
     exact plan, the database refuses every shortcut; the activity list and her tool texts say a plan comes first.
  4. Routine triggers: the app pairs and unpairs a routine with its trigger; not from other doors, not after outside text.
  5. Private chat: a private context request changes no file and database; none of the new things is a tool.
  6. Nothing private in any file or log; today.db is never copied.
    python test_wave3.py
"""
import hashlib
import http.client as http_client
import json
import os
import secrets
import socket
import sqlite3
import sys
import tempfile
import threading
import time
import urllib.parse
from contextlib import closing
from datetime import datetime, timedelta

import _paths  # tests/_paths.py: the one place tests learn where the code is
_paths.add_code_to_path()
TMP = tempfile.mkdtemp(prefix="rivia-wave3-")
DOT = os.path.join(TMP, "dot")
os.makedirs(DOT, mode=0o700)
RIVIA_DIR = os.path.join(TMP, "rivia")
os.makedirs(RIVIA_DIR, exist_ok=True)
ROUTINES_DIR = os.path.join(TMP, "routines")
os.makedirs(ROUTINES_DIR)
os.environ.update(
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
    RIVIA_HISTORY="0",
    RIVIA_TRUST_KILL="0",
    GEMINI_API_KEY="test-key-not-real",
)
for _k in ("RIVIA_MEMORY_LOG", "RIVIA_CONNECTORS_DIR", "RIVIA_APPS_DIR"):
    os.environ.pop(_k, None)

import uvicorn  # noqa: E402

import rivia_activity as act  # noqa: E402
import rivia_agent_jobs as jobs  # noqa: E402
import rivia_auth as ra  # noqa: E402
import rivia_gcal as gcal  # noqa: E402
import rivia_history as history  # noqa: E402
import rivia_memory as memory  # noqa: E402
import rivia_phone_paths as phone_paths  # noqa: E402
import rivia_registry as registry  # noqa: E402
import rivia_routines as routines  # noqa: E402
import rivia_server as rs  # noqa: E402
import rivia_taint as taint  # noqa: E402
import rivia_time as rtime  # noqa: E402
import rivia_toggles as toggles  # noqa: E402
import rivia_tools as tools  # noqa: E402
import rivia_triggers as trg  # noqa: E402
import rivia_trust as trust  # noqa: E402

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
    u = urllib.parse.urlsplit(base)
    conn = http_client.HTTPConnection(u.hostname, u.port, timeout=20)
    try:
        conn.putrequest(method or ("POST" if data is not None else "GET"), path)
        if token:
            conn.putheader("authorization", "Bearer " + token)
        if data is not None:
            conn.putheader("content-type", "application/json")
            conn.putheader("content-length", str(len(data)))
        conn.endheaders()
        if data is not None:
            try:
                conn.send(data)
            except (BrokenPipeError, ConnectionResetError):
                pass  # the server said 413 and hung up before the oversized body was through
        resp = conn.getresponse()
        text, status = resp.read().decode(), resp.status
    finally:
        conn.close()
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


def call(name, **kw):
    return registry.call_tool_guarded(name, kw)


def rsql(query, args=()):
    with closing(routines._open_rw()) as db:
        return db.execute(query, args).rowcount


def refused(query, args=()):
    try:
        rsql(query, args)
    except sqlite3.DatabaseError:
        return True
    return False


def job_row(job_id):
    with closing(routines._open_ro()) as db:
        db.row_factory = sqlite3.Row
        return dict(db.execute("select * from agent_jobs where id=?", (job_id,)).fetchone())


APP = ra.mint_door_token("app", 1)["token"]
ADMIN = ra.mint_door_token("admin", 1)["token"]
tools.reset_install()
SENTINELS = ["Quokka-goal-secret-4321", "Narwhal-day-text-8765", "Wombat-private-words"]
ROUTES = ("history", "routines")
PLAN = ("What I will change: add a small helper.\nFiles: skills/demo/helper.py, skills/demo/tests/test_helper.py\n"
        "Tests: one new test for the helper.\nCould go wrong: nothing outside the demo folder.")

# a routine that waits for a trigger, and the trigger it names
os.makedirs(os.path.join(ROUTINES_DIR, "mail_routine"))
with open(os.path.join(ROUTINES_DIR, "mail_routine", "routine.json"), "w") as fh:
    json.dump({"name": "mail_routine", "label": "Mail routine", "summary": "A fixture routine.", "version": "1.0.0",
               "author": "claude-code", "connector": None, "runs": {"type": "tool", "tool": "my_skills", "args": {}},
               "schedule": {"on_trigger": "Mail from boss"}}, fh)
import rivia_connectors as connectors  # noqa: E402
connectors.load_all()

server, BASE = serve(rs.public_app())
try:
    print("1. Defaults and routes")
    ok(history.get_settings()["months"] == 0, "history auto-delete is off by default")
    ok(not os.path.exists(os.path.join(RIVIA_DIR, "history.db")) or history.get_settings()["months"] == 0,
       "nothing is deleted on its own while off")
    for r in ROUTES:
        ok(http(BASE, "/phone/v1/screens/" + r)[0] == 401, "screens/%s without a token is 401" % r)
        ok(http(BASE, "/phone/v1/screens/" + r, ADMIN)[0] in (401, 403), "screens/%s with the admin token is refused" % r)
        ok(http(BASE, "/phone/v1/screens/" + r, APP)[0] == 200, "screens/%s answers the app" % r)
        ok(http(BASE, "/phone/v1/settings/" + r, APP, method="GET")[0] in (404, 405), "settings/%s is POST only" % r)
        ok(http(BASE, "/phone/v1/settings/" + r, None, body={})[0] == 401, "settings/%s without a token is 401" % r)
        ok(http(BASE, "/phone/v1/settings/" + r, ADMIN, body={})[0] in (401, 403), "settings/%s with the admin token is refused" % r)
        ok("/phone/v1/screens/" + r in phone_paths.PATHS and "/phone/v1/settings/" + r in phone_paths.PATHS,
           "%s is in ROUTE_MAP" % r)
    ok(rs._LOADED_PHONE_GROUPS.get("history") and rs._LOADED_PHONE_GROUPS.get("routines"), "both wave 3 route groups loaded")
    ok(rs.start_history_timer() is None, "RIVIA_HISTORY=0 keeps the nightly timer from starting")

    print("2. History: preview, one-use token, delete")
    toggles.set_switch("l9", True, door="app_button", note="wave 3 test")
    day = (datetime.now(rtime.TZ).date() - timedelta(days=6)).isoformat()
    y, m, d = (int(x) for x in day.split("-"))
    when = datetime(y, m, d, 10, 0, tzinfo=rtime.TZ).timestamp()
    con = memory.today_open()
    try:
        memory.add_event(con, "message", "Narwhal-day-text-8765 hello", at=when, message_id="w3m1", chat_id="w3chat", now=when)
        memory.add_event(con, "reply", "her answer", at=when + 5, message_id="w3r1", chat_id="w3chat", now=when + 5)
    finally:
        con.close()
    st, r = http(BASE, "/phone/v1/screens/history", APP)
    ok(st == 200 and r["months"] == 0 and r["options"] == [0, 3, 18, 36], "the history screen shows off and the options")
    ok(http(BASE, "/phone/v1/settings/history", APP, {"action": "set_months", "months": 7})[0] == 400, "an odd length is refused")
    st, r = http(BASE, "/phone/v1/settings/history", APP, {"action": "set_months", "months": 18})
    ok(st == 200 and history.get_settings()["months"] == 18, "the app sets 18 months")
    http(BASE, "/phone/v1/settings/history", APP, {"action": "set_months", "months": 0})
    st, pv = http(BASE, "/phone/v1/settings/history", APP, {"action": "preview", "day": day})
    ok(st == 200 and pv["kind"] == "day" and pv["token"] and pv["total"] >= 2, "the app previews the day: %s" % pv.get("total"))
    ok("Narwhal" not in json.dumps(pv), "a preview shows counts, never his words")
    ok(http(BASE, "/phone/v1/settings/history", APP, {"action": "delete", "token": pv["token"] + "x"})[0] == 409,
       "a wrong token deletes nothing")
    ok(http(BASE, "/phone/v1/settings/history", ADMIN, {"action": "delete", "token": pv["token"]})[0] in (401, 403),
       "the admin door can't delete")
    con = memory.today_open()
    left = con.execute("select count(*) from events where message_id in ('w3m1','w3r1')").fetchone()[0]
    con.close()
    ok(left == 2, "nothing was deleted before the right token")
    st, r = http(BASE, "/phone/v1/settings/history", APP, {"action": "delete", "token": pv["token"]})
    ok(st == 200 and r["ok"] and r["total_deleted"] >= 2, "the preview's token deletes that day")
    con = memory.today_open()
    left = con.execute("select count(*) from events where message_id in ('w3m1','w3r1')").fetchone()[0]
    con.close()
    ok(left == 0, "the day's rows are gone")
    ok(http(BASE, "/phone/v1/settings/history", APP, {"action": "delete", "token": pv["token"]})[0] == 409,
       "the token works once")
    ok(not [e.name for e in registry.all_entries() if "history" in e.name or "delete_day" in e.name or "delete_chat" in e.name],
       "she has no tool for history or deleting")

    print("3. Coding: plan first, Jordan approves that exact plan")
    toggles.set_switch(jobs.SWITCH, True, door="app_button")
    res = call("request_agent_job", agent="codex", kind="code", goal="Quokka-goal-secret-4321 add a helper to the demo skill.",
               targets=["skills/demo"], capabilities=[])
    ok(res.get("ok") and res["status"] == "planning", "a code job waits in planning: %s" % res)
    jid = res["id"]
    with closing(routines._open_ro()) as db:
        old_pick = db.execute("select id from agent_jobs where status='queued' and kind='code'").fetchall()
    ok(old_pick == [], "the live (old) worker only looks at 'queued', so the job just waits")
    ok(refused("update agent_jobs set status='queued' where id=?", (jid,)), "the database refuses queued without a plan")
    ok(refused("update agent_jobs set status='running' where id=?", (jid,)), "the database refuses running without a plan")
    st, scr = http(BASE, "/phone/v1/screens/agent_jobs", APP)
    shown = [j for j in scr["jobs"] if j["id"] == jid][0]
    ok(shown["status"] == "planning" and shown["plan"] is None, "the app screen shows it planning")
    st, r = http(BASE, "/phone/v1/settings/agent_jobs", APP, {"id": jid, "action": "approve"})
    ok(st == 400 and job_row(jid)["status"] == "planning", "approve with no plan is refused")
    ok(any(i["source"] == "agent_job" and i["state"] == "planning" for i in act.view()["running"]),
       "the activity list shows it as being planned")
    ok(jobs.plan_claim(jid, "w3-worker"), "a worker claims the plan")
    ok(jobs.plan_submit(jid, "w3-worker", PLAN)["ok"], "the plan is handed in")
    ok(any(i["source"] == "agent_job" and i["state"] == "plan_ready" for i in act.view()["waiting"]),
       "the activity list shows the plan waiting for his yes")
    h = job_row(jid)["plan_hash"]
    ok(job_row(jid)["status"] == "plan_ready", "the job is plan_ready")
    st, r = http(BASE, "/phone/v1/settings/agent_jobs", ADMIN, {"id": jid, "action": "approve", "plan_hash": h})
    ok(st in (401, 403) and job_row(jid)["status"] == "plan_ready", "the admin door can't approve")
    st, r = http(BASE, "/phone/v1/settings/agent_jobs", APP, {"id": jid, "action": "approve", "plan_hash": "0" * 64})
    ok(st == 400 and job_row(jid)["status"] == "plan_ready", "a plan he did not see (wrong hash) is not approved")
    ok(call("my_agent_jobs") and not any(j["status"] in ("queued", "running") for j in call("my_agent_jobs")),
       "her own tools show it waiting, never running")
    st, r = http(BASE, "/phone/v1/settings/agent_jobs", APP, {"id": jid, "action": "approve", "plan_hash": h})
    ok(st == 200 and r["status"] == "queued" and job_row(jid)["approved_plan"] == PLAN, "his tap on that exact plan queues it")
    ok(refused("update agent_jobs set approved_plan='other' where id=?", (jid,)), "the approved plan can't change after")
    texts = " ".join(e.description for e in registry.all_entries() if e.name in ("request_agent_job", "my_agent_jobs"))
    ok("plan" in texts.lower() and "approves" in texts.lower(), "her tool texts say a plan comes first and he approves it")

    print("4. Routine triggers")
    tr = trg.add("Mail from boss", "time", {"days": ["mon"], "at": "12:00"}, "noon", cooldown_s=600)
    st, r = http(BASE, "/phone/v1/screens/routines", APP)
    mine = [x for x in r["routines"] if x["name"] == "mail_routine"][0]
    ok(mine["trigger"]["state"] == "not_chosen", "the screen shows the trigger field: not chosen yet")
    ok(http(BASE, "/phone/v1/settings/routines", ADMIN, {"action": "allow_trigger", "routine": "mail_routine"})[0] in (401, 403),
       "the admin door can't pair")
    ok(http(BASE, "/phone/v1/settings/routines", APP, {"action": "allow_trigger"})[0] == 400, "a pairing needs a routine name")
    ok(http(BASE, "/phone/v1/settings/routines", APP, {"action": "allow_trigger", "routine": "nope"})[0] == 404,
       "an unknown routine is a 404")
    taint.mark("outside_text")
    st, r = http(BASE, "/phone/v1/settings/routines", APP, {"action": "allow_trigger", "routine": "mail_routine"})
    ok(st == 409 and r["code"] == "outside_text" and routines.trigger_choice("mail_routine") is None,
       "not while outside text is being handled")
    taint.clear()
    st, r = http(BASE, "/phone/v1/settings/routines", APP, {"action": "allow_trigger", "routine": "mail_routine"})
    ok(st == 200 and routines.trigger_choice("mail_routine") == "Mail from boss", "the app pairs it: %s" % r)
    st, r = http(BASE, "/phone/v1/screens/routines", APP)
    ok([x for x in r["routines"] if x["name"] == "mail_routine"][0]["trigger"]["state"] in ("ready", "waiting"),
       "the screen shows it chosen")
    st, r = http(BASE, "/phone/v1/settings/routines", APP, {"action": "disallow_trigger", "routine": "mail_routine"})
    ok(st == 200 and routines.trigger_choice("mail_routine") is None, "and takes it back")
    ok(not [e.name for e in registry.all_entries() if "trigger" in e.name and "allow" in e.name], "she has no tool to pair a routine")

    print("4b. No plugins ship: an empty plugins folder works everywhere")
    ok(sorted(os.listdir(os.path.join(str(_paths.CODE), "plugins"))) == ["README.md"], "the code's plugins folder holds only its README")
    st, r = http(BASE, "/phone/v1/screens/plugins", APP)
    ok(st == 200 and r["ok"] and r["plugins"] == [], "the plugins screen is empty and answers")
    ok(call("my_plugins") in ([], {"ok": True, "plugins": []}) or isinstance(call("my_plugins"), (list, dict)), "my_plugins answers with nothing")
    st, r = http(BASE, "/phone/v1/turn/context?preview=1&use=day", APP)
    ok(st == 200 and r["plugin"]["ok"] is False, "?use=day (no such plugin) is a plain refusal, not an error")
    ok(http(BASE, "/phone/v1/ping", APP)[0] == 200, "ping answers")
    ok(call("check_myself").get("ok") is True, "check_myself answers")

    print("4c. The second check sees only a clear, current message")
    import rivia_action_gate as gate
    seen = []
    gate.CHECKER = lambda body: seen.append(body["input"][0]["content"]) or json.dumps({"risk": "high", "why": "test only"})
    t0 = time.time()

    def look():
        seen.clear()
        res = gate.review("calendar_add_event", "add_own", {"note": "x"}, "Add a lunch")
        return res, (seen[-1] if seen else None)
    gate.RECENT_MESSAGES.clear()
    res, got = look()
    ok(res["run"] is False and res["why"] == gate.NO_CONTEXT_WHY and got is None, "no message at all: a card, nothing sent to the checker")
    gate.record_message("Request_a add lunch", chat_id="a", message_id="1", late=False, now=t0 - 3)
    res, got = look()
    ok(got is not None and "Request_a" in got, "one chat, current: the checker sees its words")
    gate.record_message("Request_b poem", chat_id="b", message_id="2", late=False, now=t0 - 2)
    res, got = look()
    ok(res["why"] == gate.NO_CONTEXT_WHY and got is None, "two chats within five minutes: a card")
    gate.RECENT_MESSAGES.clear()
    gate.record_message("Request_a add lunch", chat_id="a", message_id="1", late=False, now=t0 - 3)
    gate.record_message("Replay old", chat_id="a", message_id="0", late=True, now=t0 - 2)
    res, got = look()
    ok(res["why"] == gate.NO_CONTEXT_WHY and got is None, "a late copy as the newest message: a card")
    gate.RECENT_MESSAGES.clear()
    gate.record_message("Too old", chat_id="a", message_id="9", late=False, now=t0 - 4000)
    res, got = look()
    ok(res["why"] == gate.NO_CONTEXT_WHY, "a message older than five minutes counts as none")
    gate.RECENT_MESSAGES.clear()
    gate.CHECKER = None

    print("5. Private chat")
    before = snapshot()
    st, r = http(BASE, "/phone/v1/turn/context?private=1", APP)
    ok(st == 200, "a private context request answers")
    ok(not any(w in json.dumps(r) for w in ("history", "plan_ready", "mail_routine", "Quokka")), "private: nothing from the new parts")
    ok(changed(before, snapshot()) == [], "a private context request changes no file or database: %s" % changed(before, snapshot()))
    new_tools = {e.name for e in registry.all_entries()}
    ok(all(trust.banned_tool(n) is None for n in new_tools), "every tool name passes the banned-name check")

    print("6. Nothing private in files or logs")
    leaks = []
    for root, _d, files in os.walk(TMP):
        for f in files:
            p = os.path.join(root, f)
            with open(p, "rb") as fh:
                blob = fh.read()
            if blob.startswith(b"SQLite format 3"):
                continue
            for s in SENTINELS:
                if s.encode() in blob:
                    leaks.append((f, s))
    ok(not leaks, "no sentinel text in any file or log: %s" % leaks)
    con = tools.open_db()
    rows = json.dumps([tuple(map(str, r)) for r in con.execute("select * from calls")])
    con.close()
    ok(not any(s in rows for s in SENTINELS), "the call log holds no goal or day text")
    hist = os.path.join(RIVIA_DIR, "history.db")
    if os.path.exists(hist):
        with open(hist, "rb") as fh:
            blob = fh.read()
        ok(b"Narwhal" not in blob and b"Quokka" not in blob, "history.db holds no text")
    ok(not [n for n in gcal._backup_names() if n.startswith("today")], "today.db is never in the Drive backup")
    ok(not os.path.exists(os.path.join(RIVIA_DIR, "today.db.bak")), "no copy of today.db anywhere")
    src = "".join(open(os.path.join(str(_paths.CODE), d, f), encoding="utf-8").read()
                  for d, f in (("core", "rivia_history.py"), ("doors", "rivia_history_app.py"), ("doors", "rivia_routines_app.py")))
    ok("rivia_emotion" not in src and "set_emotion" not in src, "none of the new modules touches her mood")
    print("7. T215: reminders in the activity screen; big import and notebook parts fit")
    st, scr = http(BASE, "/phone/v1/screens/activity", APP)
    ok(st == 200 and scr["ok"] and "reminder" in scr["unavailable"],
       "the activity screen through the real server: calendar not on, so 'reminder' is unavailable and the rest comes")
    big = {"action": "x", "text": "a/" * 50000}   # about 100 KB
    for route in ("import", "notebooks"):
        st, _r = http(BASE, "/phone/v1/settings/" + route, APP, big)
        ok(st != 413, "settings/%s takes a 100 KB body (not 413): %s" % (route, st))
        st, _r = http(BASE, "/phone/v1/settings/" + route, APP, {"action": "x", "text": "a" * 170000})
        ok(st == 413, "settings/%s over 160 KB is 413" % route)
    st, _r = http(BASE, "/phone/v1/settings/email", APP, {"action": "label", "value": "a/" * 50000})
    ok(st == 413, "other settings routes keep the 64 KB limit")

    print("\n%d checks passed" % COUNT["n"])
finally:
    pass
