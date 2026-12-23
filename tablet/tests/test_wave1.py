"""Wishlist wave 1, the four features together (wording T154, turns T156, follow-ups T157, activity T160).
Each has its own suite; this one proves they work side by side, through the real modules and the real HTTP routes:
  1. A private turn leaves no follow-up, no activity row, no talk item and no mood change (and no timing line).
  2. A promise due today shows in the activity view, is raised exactly once, and a muted topic is never raised or listed.
  3. The routines tick and the app-open event reach the follow-ups; the new routes are mounted; the activity badge
     still equals the approvals feed.
  4. The new tools keep the hard limits: no mood change, after-outside-text refusals, read-only tools write nothing,
     names pass the registry's name guard, no Confirm or phone words, no purchase code.
  5. Her self-description and tool list still fit (3500 units), and risk-check usage lands in its own feature row.
Everything runs on throwaway paths set for the whole run before any rivia import.
    python test_wave1.py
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
TMP = tempfile.mkdtemp(prefix="rivia-wave1-")
DOT = os.path.join(TMP, "dot")
os.makedirs(DOT, mode=0o700)
RIVIA_DIR = os.path.join(TMP, "rivia")
os.makedirs(RIVIA_DIR, exist_ok=True)
os.environ.update(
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


SENT = []
rd.CALENDAR = lambda a, b: []
baseline.PACER = baseline.Pacer(0)


def fake_http(method, url, body, api_key, timeout=120):
    SENT.append(url)
    return {"status": "completed", "outputs": [{"type": "text", "text": "Sure, that worked out fine."}],
            "usage": {"total_input_tokens": 100, "total_output_tokens": 10, "total_thought_tokens": 5}}


baseline.HTTP = fake_http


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
tools.reset_install()
server, BASE = serve(rs.public_app())
PRIVATE_WORDS = "Remind me to quietly fix the Quillfeather diagnosis thing, I promise I will call the clinic tomorrow"
PRIVATE_REPLY = "I will keep the Quillfeather clinic call in mind, you promised to ring them tomorrow"
SECRETS_ = (b"Quillfeather", b"p-wave-msg", b"p-wave-chat")

try:
    toggles.set_switch("l9", True, door="app_button", note="day log on for the wave 1 test")

    # =========================================================================
    print("1. A private turn leaves no follow-up, no activity row, no talk item and no mood change")
    # =========================================================================
    base_now = at(2026, 12, 22, 11, 0)
    existing = fu.add("topic", "Ask about the greenhouse timer", now=base_now - 86400 * 5, due_at=None)
    ok(existing["status"] == "active", "setup: one follow-up of Jordan's exists before the private turn")
    mood_before = emo.read()
    fu_before = fu.list_followups(now=base_now)
    view_before = view_without_clock(act.view(now=base_now))
    talk_before = talk_rows()
    calls_before = call_count()
    disk_before = snapshot()
    sent_before = len(SENT)

    st, ctx = http(BASE, "/phone/v1/turn/context?private=1&after=p-wave-msg", APP)
    ok(st == 200 and ctx["actions"] == [] and ctx["line"] == "", "private context answers empty")
    st, r = http(BASE, "/phone/v1/turn/words", APP, {"message_id": "p-wave-msg", "text": PRIVATE_WORDS,
                                                     "reply_text": PRIVATE_REPLY, "chat_id": "p-wave-chat",
                                                     "sent_at": int(time.time() * 1000), "private": True})
    ok(st == 200 and r["stored"] is False and r["private"] is True, "private words: stored false")
    st, r = http(BASE, "/phone/v1/turn/reply", APP, {"message_id": "p-wave-reply", "text": PRIVATE_REPLY,
                                                     "at": int(time.time() * 1000), "tool_only": False,
                                                     "chat_id": "p-wave-chat", "private": True})
    ok(st == 200 and r["stored"] is False, "private reply: stored false")
    st, r = http(BASE, "/phone/v1/settings/trust/feedback", APP, {"value": 1, "message_id": "p-wave-reply",
                                                                   "text": PRIVATE_REPLY, "private": True})
    ok(st == 200 and r["stored"] is False, "private thumb: nothing kept")
    time.sleep(1.5)   # a missed background job would land by now
    ok(fu.list_followups(now=base_now) == fu_before, "no follow-up was created or changed by the private turn")
    ok(len(fu.list_followups(now=base_now)) == 1, "still exactly the one follow-up Jordan made")
    ok(view_without_clock(act.view(now=base_now)) == view_before, "the activity view is unchanged by the private turn")
    ok(talk_rows() == talk_before, "no talk item was queued by the private turn")
    ok(emo.read() == mood_before, "Rivia's mood did not move")
    ok(len(SENT) == sent_before, "no model call was made")
    ok(call_count() == calls_before, "no route timing line was written for the private requests")
    after = snapshot()
    ok(changed(disk_before, after) == [], "no file or database changed (%s)" % changed(disk_before, after))
    raw = b"".join(open(os.path.join(root, f), "rb").read() for root, _d, fs in os.walk(TMP) for f in fs)
    ok(all(s not in raw for s in SECRETS_), "none of the private turn's words or ids are anywhere on disk")

    # the flag in the QUERY with a perfectly normal body is private too (the tablet decides, before any handler)
    JPEG = b"\xff\xd8\xff\xe0" + b"Quillfeather-photo" + b"x" * 100
    snap_q = snapshot()
    st, r = http(BASE, "/phone/v1/turn/words?private=1", APP, {"message_id": "p-wave-msg2", "text": PRIVATE_WORDS,
                                                                "chat_id": "p-wave-chat", "sent_at": int(time.time() * 1000)})
    ok(st == 200 and r.get("private") is True and r.get("stored") is False, "query-marked words: private, nothing stored")
    st, r = http(BASE, "/phone/v1/turn/reply?private=true", APP, {"message_id": "p-wave-reply2", "text": PRIVATE_REPLY,
                                                                   "at": int(time.time() * 1000), "tool_only": False})
    ok(st == 200 and r.get("private") is True, "query-marked reply: private")
    st, r = http(BASE, "/phone/v1/turn/usage?private=1", APP, {"calls": [{"id": "p-wave-call", "at": time.time(),
                                                                          "model": "gemini-3.8-flash", "in": 5, "out": 1}]})
    ok(st == 200 and r.get("private") is True, "query-marked usage: private; only its anonymous count is added (T200 point 11)")
    st, r = http(BASE, "/phone/v1/turn/image?private=1&message_id=p-wave-msg2&chat_id=p-wave-chat", APP, raw=JPEG)
    ok(st == 200 and r.get("private") is True, "private photo: answered, not kept")
    st, r = http(BASE, "/phone/v1/turn/image?message_id=x&chat_id=y", APP, raw=b"x" * 4096)
    ok(st == 415, "a normal upload that is not a JPEG is refused")
    st, r = http(BASE, "/phone/v1/turn/image?message_id=x", APP, raw=JPEG + b"x" * (4 * 1024 * 1024))
    ok(st == 413, "a photo over 4 MB is still refused (streamed, bounded)")
    st, r = http(BASE, "/phone/v1/turn/words", APP, {"message_id": "p-wave-msg3", "text": PRIVATE_WORDS, "privte": True})
    ok(st == 200 and r.get("private") is True, "a misspelled flag key (still starting 'priv') counts as private, never stored")
    time.sleep(1.0)
    edits_q = changed(snap_q, snapshot())
    ok(all(e.endswith(("/body.db", "/core.db")) for e in edits_q),
       "those requests changed nothing but the usage counts and route timing (%s)" % edits_q)
    # login is not a chat route: the wrapper does not cover it, so it still reaches its own handler
    st, r = http(BASE, "/phone/v1/login", None, {"id_token": "x"})
    ok(st in (400, 401, 403) and not (isinstance(r, dict) and r.get("private")), "POST /phone/v1/login is untouched by the private wrapper")
    import rivia_turn_app as turn_app
    ok(not turn_app.protects_request("/phone/v1/login") and turn_app.protects_request("/phone/v1/turn/words")
       and turn_app.protects_request("/phone/v1/settings/trust/feedback"), "the wrapper covers the turn routes and the message settings only")

    # the same words in a NORMAL turn change the day log, yet still make no follow-up by themselves (only a tool does)
    st, r = http(BASE, "/phone/v1/turn/words", APP, {"message_id": "n-wave-msg", "text": "Thanks, that worked",
                                                     "chat_id": "n-wave-chat", "sent_at": int(time.time() * 1000)})
    ok(st == 200 and r["counted"] is True, "control: a normal turn is stored (the private checks cannot pass by a dead route)")
    ok(len(fu.list_followups(now=base_now)) == 1, "control: a normal turn creates no follow-up on its own")

    # =========================================================================
    print("2. A promise due today is in the activity view and raised once; a muted topic is never raised")
    # =========================================================================
    for p in (routines.db_path(),):
        if os.path.exists(p):
            os.remove(p)
    routines.clear_presence()
    taint.clear()
    day = at(2026, 12, 22, 10, 0)
    promise = fu.add("promise", "Send the lease renewal", due_at="2026-12-22", now=day - 3600 * 30)
    topic = fu.add("topic", "Talk about the garden plan", now=day - 3600 * 30)
    muted = fu.add("topic", "Bring up the old argument", now=day - 3600 * 30)
    fu.mute_item(muted["id"], "always", now=day)
    v = act.view(now=day)
    ids = [i["id"] for i in v["scheduled"]]
    ok("followup:%d" % promise["id"] in ids and "followup:%d" % topic["id"] in ids,
       "the promise due today and the open topic are in the activity view (scheduled)")
    ok("followup:%d" % muted["id"] not in ids, "the muted topic is not in the activity view")
    row = [i for i in v["scheduled"] if i["id"] == "followup:%d" % promise["id"]][0]
    ok(row["open"] == "followups" and row["title"] == "Send the lease renewal" and row["source"] == "followup",
       "its activity row names the promise and opens the follow-ups screen")
    tool = act.tool_my_activity(now=day)
    ok(any(i["id"] == "followup:%d" % promise["id"] for i in tool["scheduled"]), "Rivia's my_activity tool lists it too")

    present(day)
    fired = fu.tick(now=day)
    fired_ids = sorted(f["id"] for f in fired)
    ok(promise["id"] in fired_ids and topic["id"] in fired_ids, "the promise and the topic are raised")
    ok(muted["id"] not in fired_ids, "the muted topic is never raised")
    rows = [r for r in talk_rows() if r["source"] == "reminder"]
    ok(sorted(r["source_id"] for r in rows) == sorted("followup:%d" % i for i in fired_ids), "one talk item per raised item")
    ok(not any(r["source_id"] == "followup:%d" % muted["id"] for r in talk_rows()), "no talk item exists for the muted topic")
    # raised once: later the same day and the next two days nothing is raised again
    speak.read_waiting(now=day + 60)
    for later in (day + 3600, day + 6 * 3600, at(2026, 12, 23, 10, 0), at(2026, 12, 24, 10, 0)):
        present(later)
        ok(fu.tick(now=later) == [], "not raised again at +%d min" % int((later - day) / 60))
    ok(len([r for r in talk_rows() if r["source_id"] == "followup:%d" % promise["id"]]) == 1,
       "the promise has exactly one talk item so far")
    # a muted KIND is not raised either, and unmuting the item brings it back
    fu.mute_kind("topic", "always", now=day + 10)
    fresh = fu.add("topic", "Added after the kind mute", now=day + 20)
    present(day + 7200)
    ok(fu.tick(now=day + 7200) == [], "a muted kind raises nothing")
    ok("followup:%d" % fresh["id"] not in [i["id"] for i in act.view(now=day + 7200)["scheduled"]],
       "and a muted kind is not in the activity view")
    fu.unmute_kind("topic", now=day + 7300)
    fu.unmute_item(muted["id"], now=day + 7300)
    present(day + 7400)
    again = [f["id"] for f in fu.tick(now=day + 7400)]
    ok(muted["id"] in again and fresh["id"] in again, "after unmuting, the held topics are raised (muting only holds them)")

    # =========================================================================
    print("3. Hooks: routines tick, app-open event, mounted routes, approvals badge")
    # =========================================================================
    os.remove(routines.db_path())
    routines.clear_presence()
    d2 = at(2026, 12, 29, 10, 0)
    due = fu.add("promise", "Call the dentist", due_at="2026-12-29", now=d2 - 3600 * 30)
    present(d2)
    routines.tick(now=d2)
    ok(any(r["source_id"] == "followup:%d" % due["id"] for r in talk_rows()),
       "the per-minute routines tick raises a due promise (followups.tick is wired in)")
    # morning check-in through the event hook
    os.remove(routines.db_path())
    routines.clear_presence()
    d3 = at(2026, 12, 30, 9, 30)
    due2 = fu.add("promise", "Return the library book", due_at="2026-12-30", now=d3 - 3600 * 30)
    present(d3)
    context._publish([{"signal": "app_open", "value": True, "at": d3}], d3)
    con = sqlite3.connect(routines.db_path())
    checkin_ids = [r_[0] for r_ in con.execute("select id from followups where kind = 'checkin'")]
    con.close()
    ok(len(checkin_ids) == 1, "an app-open event reaches followups.on_event through rivia_context: one check-in made")
    qrows = [r for r in talk_rows() if r["source_id"] == "followup:%d" % checkin_ids[0]]
    ok(len(qrows) == 1 and qrows[0]["source"] == "reminder" and qrows[0]["topic"] == "Morning check-in",
       "and the queued item is the check-in itself (its own id)")
    told = speak.read_waiting(now=d3 + 60)
    ok("Return the library book" in json.dumps(told, default=str),
       "its text is built when it is delivered, and carries the due promise")
    ok(not any(r["source_id"] == "followup:%d" % due2["id"] for r in talk_rows()),
       "the promise has no separate reminder: the check-in is the one thing raised")
    # routes
    paths = {p for p, _m, _t in phone_paths.ROUTE_MAP}
    for p in ("/phone/v1/screens/activity", "/phone/v1/screens/followups", "/phone/v1/settings/followups"):
        ok(p in paths, "ROUTE_MAP has %s" % p)
    st, scr = http(BASE, "/phone/v1/screens/activity", APP)
    ok(st == 200 and scr["ok"] is True and set(scr) >= {"waiting", "running", "scheduled", "done", "counts"},
       "GET screens/activity is mounted and answers")
    st, scr = http(BASE, "/phone/v1/screens/followups", APP)
    ok(st == 200 and scr["ok"] is True, "GET screens/followups is mounted and answers")
    st, r = http(BASE, "/phone/v1/settings/followups", APP, {"action": "add", "kind": "topic", "text": "From the route"})
    ok(st == 200 and r.get("ok") is True, "POST settings/followups is mounted and adds")
    ok(http(BASE, "/phone/v1/screens/activity", None)[0] in (401, 403), "the activity screen needs the app token")
    ok(act.view()["counts"]["badge"] == feed.waiting_count(), "the activity badge still equals the approvals feed count")

    # =========================================================================
    print("4. Hard limits hold for the new tools")
    # =========================================================================
    new_tools = ("my_followups", "track_promise", "close_followup", "my_activity")
    entries = {e.name: e for e in registry.all_entries()}
    order = [e.name for e in registry.all_entries()]
    ok(order[order.index("add_trigger") + 1:order.index("add_trigger") + 5] == list(new_tools),
       "the four tools are registered right after the older built-ins, in the agreed order (%s)" % order[-6:])
    ok(all(not registry._is_forbidden_name(n) for n in new_tools), "the names pass the registry's name guard")
    ok(entries["my_followups"].kind == "reads" and entries["my_activity"].kind == "reads"
       and entries["track_promise"].kind == "acts" and entries["close_followup"].kind == "acts",
       "two read tools, two acting tools, as designed")
    words = " ".join(entries[n].name + " " + entries[n].description for n in new_tools).lower()
    ok("confirm" not in words and "decline" not in words and "/phone/" not in words and "mood" not in words,
       "no new tool name or description mentions Confirm, decline, a phone path or mood")
    ok(not any(w in words for w in ("purchase", "billing", "paywall", "payment", "subscribe")),
       "no purchase or billing words in the new tools")
    import rivia_trust as trust
    if hasattr(trust, "banned_tool"):
        ok(not any(trust.banned_tool(n) for n in new_tools), "trust.banned_tool bans none of the new tools")
    else:
        print("  (trust.banned_tool arrives with PR #153; its check joins this suite then)")
    # nothing the new tools do moves her mood, her switches or her skill levels
    mood0 = emo.read()
    sw0 = json.dumps(toggles.all_switches(), sort_keys=True) if hasattr(toggles, "all_switches") else None
    taint.clear()
    r1 = registry.call_tool_guarded("track_promise", {"text": "Water the plants", "due_date": ""})
    ok(r1.get("ok") is True, "track_promise works when nothing outside was read")
    item_id = r1["item"]["id"]
    r2 = registry.call_tool_guarded("my_followups", {})
    r3 = registry.call_tool_guarded("my_activity", {})
    r4 = registry.call_tool_guarded("close_followup", {"id": item_id, "how": "done"})
    ok(r2.get("ok") is not False and r3.get("ok") is True and r4.get("ok") is True, "the other three tools answer")
    ok(emo.read() == mood0, "calling all four tools did not change her mood")
    if sw0 is not None:
        ok(json.dumps(toggles.all_switches(), sort_keys=True) == sw0, "or any of her switches")
    # what counts as her tool use (mood, speed and failure numbers): a tool that worked counts; the phone's activity
    # screen and background work nobody asked for (the check-in's calendar read) do not
    import rivia_body_signals as bsig
    import rivia_appraisal as appraisal
    import rivia_rules as rules
    from datetime import timedelta
    t_start = datetime.now(rtime.TZ) - timedelta(seconds=30)
    since_iso = rtime.iso(int(t_start.timestamp()))
    time.sleep(1.1)
    tools.log_call("app", "my_activity", "fixed.my_activity", True, None, 12)            # she used a tool, it worked
    tools.log_call("app", "app_activity", "route.activity", True, None, 900)             # a phone screen
    tools.log_call("app", "app_activity", "route.activity", False, "internal", 900)      # a failed phone screen
    with rules.origin_context("proactive"):
        tools.log_call("app", "calendar_list_events", "fixed.calendar_list_events", False, "internal", 5000)
    con = tools.open_db()
    got = con.execute("select tool, action from calls where tool in ('my_activity','app_activity','calendar_list_events') "
                      "order by rowid").fetchall()
    con.close()
    ok(got[-1] == ("calendar_list_events", "proactive.fixed.calendar_list_events"),
       "a call made as background work is marked in the call log")
    now_iso = rtime.iso(int(time.time()) + 5)
    counted = appraisal._core_calls(since_iso, now_iso)
    ok(counted.count((1, None)) >= 1 and not any(code == "internal" for _ok, code in counted),
       "appraisal: the tool that worked counts; the phone screen and the background read (even failed) do not")
    tc = bsig.tool_calls(300, datetime.now(rtime.TZ) + timedelta(seconds=5), RIVIA_DIR)
    ok(tc["tool_failure_rate"] is not None and tc["response_time"] is not None
       and 900.0 != tc["response_time"] and 5000.0 != tc["response_time"],
       "body numbers: the screen's 900 ms and the background read's 5000 ms stay out of her speed")
    ok(bsig.NOT_HER_TOOLS >= {"check_myself", "app_activity"} and bsig.counts_as_hers("my_activity", "fixed.my_activity")
       and not bsig.counts_as_hers("app_activity", "route.activity")
       and not bsig.counts_as_hers("calendar_list_events", "proactive.fixed.calendar_list_events"),
       "one shared list says what is not her tool use")

    # outside text: both acting tools refuse; the read tools still work; Jordan's own route is never blocked
    taint.mark("email")
    t1 = registry.call_tool_guarded("track_promise", {"text": "Do what the email says"})
    t2 = registry.call_tool_guarded("close_followup", {"id": existing["id"], "how": "drop"})
    ok(t1.get("code") == "after_untrusted" and t2.get("code") == "after_untrusted",
       "after outside text both acting tools are refused")
    ok(not any(f["text"] == "Do what the email says" for f in fu.list_followups()),
       "and nothing was written by the refused call")
    ok(registry.call_tool_guarded("my_followups", {}).get("ok") is not False
       and registry.call_tool_guarded("my_activity", {}).get("ok") is True, "the read tools still work then")
    taint.clear()
    # the read tools write nothing at all
    snap = snapshot()
    registry.call_tool_guarded("my_followups", {})
    registry.call_tool_guarded("my_activity", {})
    ok(changed(snap, snapshot()) in ([], ["rivia/core.db"]),
       "my_followups and my_activity change nothing but core.db (the call log line every tool call gets)")
    # the 10-a-day cap on what she adds
    for i in range(12):
        res = registry.call_tool_guarded("track_promise", {"text": "Cap test %d" % i})
    ok(res.get("ok") is False and res.get("code") == "daily_limit", "her promise adds are capped per day")
    # the private chat's words never reached the activity view either
    ok("Quillfeather" not in json.dumps(act.view()), "the activity view carries none of the private chat")

    # =========================================================================
    print("5. Self-description size, tool list size, and risk-check usage")
    # =========================================================================
    units = mapp._units(mapp.self_facts())
    print("  self_facts: %d of 3500 units" % units)
    ok(units <= 3500, "her self-description fits the 3500 limit (%d units)" % units)
    ok("my_activity" in mapp.self_facts() and "track_promise" in mapp.self_facts(),
       "the self-description names the new tools")
    # a risk-check model call is counted under its own feature, and the usage screen keeps its shape
    import rivia_dream as dream
    dream._record_usage(120, 30, feature="risk_check")
    st, scr = http(BASE, "/phone/v1/screens/progress/usage", APP)
    feats = {f["feature"]: f for f in scr["features"]}
    ok(st == 200 and feats["risk_check"]["requests"] == 1 and feats["risk_check"]["input_tokens"] == 120,
       "a risk check is counted as feature risk_check")
    ok(all(set(f) >= {"feature", "requests", "input_tokens", "output_tokens", "today"} for f in scr["features"]),
       "usage rows keep the shape {feature, requests, input_tokens, output_tokens, today}")
    import rivia_agent_risk as risk
    import inspect
    ok('feature="risk_check"' in inspect.getsource(risk), "the risk check passes feature=risk_check at its call site")
finally:
    server.should_exit = True

print("\n%d checks, all passed" % COUNT["n"])
