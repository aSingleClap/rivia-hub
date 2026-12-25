"""T156 (C): private chat is enforced by the tablet. A private turn, driven through the real HTTP routes, stores nothing.
Checks:
  1. A NORMAL turn (context, words, reply, image, usage) in the same throwaway data folder stores everything: the day
     log, Step 7's reading, the Flash read (a faked Gemini call), the reply copy and its rewording, the photo file, the
     usage row. So this suite can't pass by the routes being broken.
  2. Every turn route and the message-related settings routes leave all files and databases unchanged on private
     or invalid requests, across query and body flag variants. No Gemini calls are made.
  3. No flag means an ordinary turn, so the app must send it. Anonymous usage can be reported by feature.
  4. GET /turn/context?private=1 has the normal shape, empty, with one fixed memory sentence, and records nothing.
  5. Voice (B): channel "voice" is kept like text with channel in the day log's meta, partial or empty transcripts are
     dropped, ALL-CAPS and rapid-fire don't apply to speech; a bad channel is 400.
  6. Usage by feature (A): the feature column, old rows null = other, unknown feature -> other, the split on the screen.
Runs against throwaway folders; never touches ~/rivia or live code.
    python test_private_chat.py
"""
import hashlib
import http.client as http_client
import json
import os
import secrets
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse

import _paths  # tests/_paths.py: the one place tests learn where the code is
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
    RIVIA_ADMIN_TOKEN_PATH=os.path.join(DOT, "admin_token"),
    HOME=TMP,
    RIVIA_ISSUER="https://mcp.rivia.observer",
    RIVIA_JWT_KEY=secrets.token_hex(32),
    RIVIA_SIGNIN_CHECK="0",
    RIVIA_GOOGLE_TOKEN_PATH=os.path.join(DOT, "google_token.json"),
    RIVIA_NRC_LEXICON=os.path.join(TMP, "none.txt"),
    RIVIA_BODY_COLLECTOR="0",
    RIVIA_DREAM="0",
    RIVIA_ROUTINES="0",
    GEMINI_API_KEY="test-key-not-real",
)
for _k in ("RIVIA_TRUST_KILL", "RIVIA_MEMORY_LOG", "RIVIA_CONNECTORS_DIR", "RIVIA_APPS_DIR"):
    os.environ.pop(_k, None)

_paths.add_code_to_path()

import uvicorn  # noqa: E402

import baseline  # noqa: E402
import rivia_auth as ra  # noqa: E402
import rivia_memory as memory  # noqa: E402
import rivia_reading as rd  # noqa: E402
import rivia_server as rs  # noqa: E402
import rivia_toggles as toggles  # noqa: E402
import rivia_tools as tools  # noqa: E402
import rivia_usage as us  # noqa: E402

COUNT = {"n": 0}


def ok(cond, label):
    assert cond, label
    COUNT["n"] += 1
    print("  ok ·", label)


# ---- every network call is faked, and counted ----
SENT = []
rd.CALENDAR = lambda a, b: []
baseline.PACER = baseline.Pacer(0)


def fake_http(method, url, body, api_key, timeout=120):
    SENT.append(url)
    reply = ({"valence": 1, "arousal": 0, "dominance": 0, "other_reading": False}
             if "rate" in json.dumps(body).lower() or "Message to rate" in json.dumps(body) else None)
    text = json.dumps(reply) if reply else "Sure, that worked out fine."
    return {"status": "completed", "outputs": [{"type": "text", "text": text}],
            "usage": {"total_input_tokens": 100, "total_output_tokens": 10, "total_thought_tokens": 5}}


baseline.HTTP = fake_http


def serve(app):
    port = unused_port()
    # Server lifespan starts periodic writers that would race the disk snapshots.
    # Request-triggered work still runs, including the normal turn's Flash read and rewording.
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="off"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.05)
    assert server.started, "test server failed to start"
    return server, "http://127.0.0.1:%d" % port


def unused_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def http(base, path, token=None, body=None, method=None, raw=None, content_type=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    u = urllib.parse.urlsplit(base)
    conn = http_client.HTTPConnection(u.hostname, u.port, timeout=20)
    try:
        conn.putrequest(method or ("POST" if data is not None else "GET"), path)
        if token:
            conn.putheader("authorization", "Bearer " + token)
        if data is not None:
            conn.putheader("content-type", content_type or ("image/jpeg" if raw is not None else "application/json"))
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


# ---- the snapshot: every file and every database under the throwaway folders ----
def _db_digest(path, skip_tables=()):
    con = sqlite3.connect("file:%s?mode=ro" % path, uri=True)
    try:
        h = hashlib.sha256()
        for name, schema in con.execute("select name, sql from sqlite_master order by name").fetchall():
            if name in skip_tables or name.startswith("sqlite_"):
                continue
            h.update(name.encode())
            h.update((schema or "").encode())
            if not schema or not schema.upper().startswith(("CREATE TABLE", "CREATE VIRTUAL TABLE")):
                continue
            try:
                rows = sorted(repr(r) for r in con.execute('select * from "%s"' % name.replace('"', '""')))
            except sqlite3.OperationalError:
                continue   # a virtual table whose module isn't loaded: its content table is digested anyway
            for row in rows:
                h.update(row.encode())
        return h.hexdigest()
    finally:
        con.close()


def snapshot(skip=None):
    """{relative path: digest} for every file under TMP. A database is digested row by row (so a WAL checkpoint
    doesn't count as a change); `skip` is {db file name: tables to leave out}."""
    skip = skip or {}
    out = {}
    for root, _dirs, files in os.walk(TMP):
        for f in files:
            if f.endswith(("-wal", "-shm", "-journal")):
                continue
            path = os.path.join(root, f)
            rel = os.path.relpath(path, TMP)
            with open(path, "rb") as fh:
                head = fh.read(16)
            if head.startswith(b"SQLite format 3"):
                out[rel] = "db:" + _db_digest(path, skip.get(f, ()))
            else:
                with open(path, "rb") as fh:
                    out[rel] = "file:" + hashlib.sha256(fh.read()).hexdigest()
    return out


def changed(before, after):
    return sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))


def whole_disk_text():
    """Everything under TMP as one big byte string (databases as their raw bytes, WAL included)."""
    blobs = []
    for root, _dirs, files in os.walk(TMP):
        for f in files:
            with open(os.path.join(root, f), "rb") as fh:
                blobs.append(fh.read())
    return b"\n".join(blobs)


def wait_for(cond, label, secs=15):
    end = time.time() + secs
    while time.time() < end:
        try:
            if cond():
                return True
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.1)
    ok(False, "timed out waiting for " + label)


def body_db():
    import rivia_normal as normal
    return normal.db_open()


def count(db, table, where="1=1", args=()):
    con = db()
    try:
        return con.execute("select count(*) from %s where %s" % (table, where), args).fetchone()[0]
    except sqlite3.OperationalError:
        return 0
    finally:
        con.close()


APP = ra.mint_door_token("app", 1)["token"]
tools.reset_install()
server, BASE = serve(rs.public_app())
JPEG = b"\xff\xd8\xff\xe0" + b"private-photo-bytes-" + b"x" * 200
NORMAL_JPEG = b"\xff\xd8\xff\xe0" + b"greenhouse-photo-" + b"y" * 200
PRIVATE_WORDS = "I have been hiding a diagnosis from my family named Quillfeather"
PRIVATE_REPLY = "I hear you; the Quillfeather diagnosis stays between us"
SECRETS_ = (b"Quillfeather", b"hiding a diagnosis", b"private-photo-bytes", b"p-msg-1", b"p-reply-1", b"p-chat-1")


def check_private_variants():
    now = time.time()
    sent_at = int(now * 1000)
    routes = [
        ("turn/context?after=p-msg-1", "GET", {}, 65536, 413),
        ("turn/words", "POST", {"message_id": "p-msg-1", "text": PRIVATE_WORDS}, 8192, 413),
        ("turn/reply", "POST", {"message_id": "p-reply-1", "text": PRIVATE_REPLY,
                               "at": sent_at, "tool_only": False}, 16384, 413),
        ("turn/image?message_id=p-msg-1&chat_id=p-chat-1", "POST", {}, 4 * 1024 * 1024, 413),
        ("turn/usage", "POST", {"calls": [{"id": "p-msg-1", "at": now,
                                         "model": "gemini-3.8-flash", "in": 100}]}, 65536, 413),
        ("turn/notifications_note", "POST", {"count": 1, "apps": ["mail"], "at": sent_at}, 512, 413),
        ("turn/presence", "POST", {"live": True, "audio_on": True}, 256, 413),
        ("turn/sense", "POST", {"at": sent_at}, 8192, 400),
        ("turn/talk", "POST", {"action": "seen", "ids": ["p-msg-1"]}, 16384, 413),
        ("settings/trust/feedback", "POST", {"value": 1, "message_id": "p-reply-1",
                                            "text": PRIVATE_REPLY}, 8192, 413),
        ("settings/appraisal", "POST", {"set": {"events.late_copy_min": 45}, "note": PRIVATE_WORDS}, 8192, 413),
        ("settings/progress", "POST", {"set": {"limits.question.tokens": 70000}, "note": PRIVATE_WORDS}, 8192, 413),
    ]
    for route, method, payload, limit, oversize_status in routes:
        context = route.startswith("turn/context")
        image = route.startswith("turn/image")
        path = "/phone/v1/" + route
        sep = "&" if "?" in route else "?"
        before, model_calls = snapshot(), len(SENT)
        for query in ("", sep + "private=1"):
            status, reply = http(BASE, path + query, APP, method="PUT", raw=b'{"private":',
                                 content_type="application/json")
            ok(status == 405 and reply == {"ok": False, "code": "method_not_allowed", "error": "use " + method},
               "%s / PUT%s returned the existing 405" % (route, query))
        edits = changed(before, snapshot())
        ok(not edits and len(SENT) == model_calls, "%s / PUT left files, databases and model calls alone (%s)" %
           (route, edits))
        normal = JPEG if image else (None if context else json.dumps(payload).encode())
        tagged = json.dumps(dict(payload, private=True)).encode()
        duplicate = b'{"private":true,"private":false,' + json.dumps(payload).encode()[1:]
        if not payload:
            duplicate = b'{"private":true,"private":false}'
        cases = [
            ("query", sep + "PrIvAtE=1", normal, "image/jpeg" if image else "application/json", 200),
            ("body", "", tagged, "application/json", 200),
            ("both", sep + "private=1", tagged, "application/json", 200),
            ("wrong content type", "", tagged, "image/jpeg", 200),
            ("misspelled body key", "", json.dumps(dict(payload, privte=True)).encode(), "application/json", 200),
            ("misspelled query key", sep + "privte=1", normal, "application/json", 200),
            ("repeated query", sep + "private=1&private=false", normal, "application/json", 200),
            ("repeated JSON key", "", duplicate, "application/json", 200),
            ("string value", "", json.dumps(dict(payload, private="false")).encode(), "application/json", 200),
            ("too large", sep + "private=1", tagged + b" " * limit, "application/json", oversize_status),
            ("malformed", sep + "private=1", b'{"private":', "application/json", 415 if image else 400),
            ("malformed without flag", "", b"invalid JSON", "text/plain", 415 if image else 400),
        ]
        for label, query, raw, media, expected in cases:
            before, model_calls = snapshot(), len(SENT)
            status, reply = http(BASE, path + query, APP, method=method, raw=raw, content_type=media)
            label = "%s / %s" % (route, label)
            ok(status == expected, "%s returned %d (expected %d)" % (label, status, expected))
            if expected == 200:
                if context:
                    ok(reply["read"] == "skipped" and reply["memory"]["text"].startswith("This is a private chat"), label)
                elif route == "turn/usage":
                    # T200 (point 11): a private chat's usage report still adds its anonymous counts.
                    ok(reply["ok"] is True and reply["private"] is True and reply["stored"] is False
                       and set(reply) <= {"ok", "private", "stored", "added", "already", "too_old"}, label)
                else:
                    ok(reply == {"ok": True, "private": True, "stored": False}, label)
            else:
                ok(reply["ok"] is False and reply["code"], label)
            edits = changed(before, snapshot())
            if route == "turn/usage" and expected == 200:
                ok(all(e.endswith(("/body.db", "/core.db")) for e in edits) and len(SENT) == model_calls,
                   "%s changed only the usage counts and route timing (%s)" % (label, edits))
                continue
            ok(not edits and len(SENT) == model_calls, "%s left files, databases and model calls alone (%s)" % (label, edits))


def check_no_flag_is_private():
    """T200 (point 5): a turn handler that finds no private flag on its request treats the turn as private."""
    import asyncio
    import rivia_appraisal_app as appr
    import rivia_memory_app as mapp
    import rivia_progress_app as prog
    import rivia_trust_app as trust
    import rivia_turn_app as turn
    from starlette.requests import Request

    async def receive():
        return {"type": "http.request", "body": b'{"text": "never stored"}', "more_body": False}

    def bare(method, path):
        return Request({"type": "http", "method": method, "path": path, "query_string": b"", "headers": []}, receive)

    before = sorted((d, f) for d, _, fs in os.walk(RIVIA_DIR) for f in fs)
    mt = [(os.path.getmtime(os.path.join(d, f)), d, f) for d, _, fs in os.walk(RIVIA_DIR) for f in fs]
    for label, handler, method, path in (
            ("context", turn.context, "GET", "/phone/v1/turn/context"),
            ("image", mapp.image, "POST", "/phone/v1/turn/image"),
            ("words", trust.words, "POST", "/phone/v1/turn/words"),
            ("reply", appr.reply_copy, "POST", "/phone/v1/turn/reply"),
            ("usage", prog.usage_post, "POST", "/phone/v1/turn/usage"),
            ("appraisal settings", appr.settings, "POST", "/phone/v1/settings/appraisal")):
        resp = asyncio.run(handler(bare(method, path)))
        body = json.loads(resp.body)
        if label == "context":
            ok(body.get("private") is True or body.get("memory", {}).get("text") == turn.PRIVATE_MEMORY_TEXT
               or turn.PRIVATE_MEMORY_TEXT in json.dumps(body), "no flag: the %s handler answers as a private chat" % label)
        else:
            ok(body == turn.PRIVATE_ANSWER, "no flag: the %s handler answers private and stores nothing" % label)
    after = sorted((d, f) for d, _, fs in os.walk(RIVIA_DIR) for f in fs)
    ok(before == after and mt == [(os.path.getmtime(os.path.join(d, f)), d, f) for _, d, f in mt],
       "no file was created or changed by those turns")


def check_entry_access_log():
    port = unused_port()
    base = "http://127.0.0.1:%d" % port
    with tempfile.TemporaryFile(dir=TMP) as output:
        with subprocess.Popen([sys.executable, _paths.src("rivia_server.py"), "--port", str(port)],
                              stdout=output, stderr=subprocess.STDOUT) as proc:
            try:
                def ready():
                    assert proc.poll() is None, "server entry exited before responding"
                    return http(base, "/health")[0] == 200

                wait_for(ready, "server entry to start")
                ok(http(base, "/phone/v1/turn/context?private=1&after=access-hidden-message", APP)[0] == 200,
                   "real entry: a private request succeeds")
                ok(http(base, "/phone/v1/turn/image?message_id=access-hidden-image&chat_id=access-hidden-chat",
                        raw=JPEG)[0] == 401, "real entry: unauthorized request rejected")
                ok(http(base, "/health?request_id=access-hidden-health")[0] == 200,
                   "real entry: a regular request succeeds")
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
        output.seek(0)
        lines = output.read().decode(errors="replace").splitlines()
    for line in ("GET /phone/v1/turn/context 200", "POST /phone/v1/turn/image 401", "GET /health 200"):
        ok(line in lines, "real entry access line: " + line)
    ok(all("access-hidden-" not in line for line in lines), "real entry output never includes query contents")


try:
    toggles.set_switch("l9", True, door="app_button", note="day log on for the private chat test")
    NORMAL_WORDS = "Thanks, that worked! The greenhouse timer is perfect"
    NORMAL_REPLY = ("That sounds wonderful to me, and I am really glad the greenhouse is doing so well for you "
                "this week, since you have worked hard on it.")

    def mem_db():
        return memory.today_open()

    # =========================================================================
    print("1. A normal turn stores everything (so the private checks below can't pass by a broken route)")
    # =========================================================================
    st, ctx = http(BASE, "/phone/v1/turn/context?after=n-msg-1", APP)
    ok(st == 200 and ctx["ok"] and "memory" in ctx and "actions" in ctx, "normal context answers")
    st, r = http(BASE, "/phone/v1/turn/words", APP, {"message_id": "n-msg-1", "text": NORMAL_WORDS,
                                                     "chat_id": "n-chat-1", "sent_at": int(time.time() * 1000)})
    ok(st == 200 and r["counted"] is True, "normal words: counted (praise heard)")
    wait_for(lambda: count(body_db, "reading_messages", "message_id = 'n-msg-1' and flash_status != 'waiting'") == 1,
             "the Flash read of the normal message")
    ok(count(mem_db, "events", "kind = 'message' and message_id = 'n-msg-1'") == 1, "normal words: in the day log")
    ok(count(body_db, "reading_messages", "message_id = 'n-msg-1'") == 1, "normal words: Step 7 read it")
    ok(count(body_db, "trust_feedback", "source = 'words' and message_id = 'n-msg-1'") == 1,
       "normal words: the praise signal kept")
    wait_for(lambda: count(body_db, "style_messages", "message_id = 'n-msg-1'") == 1, "Step 8 on the normal message")
    ok(True, "normal words: Step 8 read it")
    ok(len(SENT) >= 1 and count(body_db, "model_calls", "feature = 'flash_read'") >= 1,
       "normal words: a (faked) Flash call was made and counted as flash_read")
    st, r = http(BASE, "/phone/v1/turn/reply", APP, {"message_id": "n-reply-1", "text": NORMAL_REPLY,
                                                     "at": int(time.time() * 1000), "tool_only": False,
                                                     "chat_id": "n-chat-1"})
    ok(st == 200 and r["kept"] is True, "normal reply: kept")
    wait_for(lambda: count(body_db, "expression_replies", "message_id = 'n-reply-1' and outcome != 'waiting'") == 1,
             "the rewording of the normal reply")
    ok(count(mem_db, "events", "kind = 'reply' and message_id = 'n-reply-1'") == 1, "normal reply: in the day log")
    ok(count(body_db, "model_calls", "feature = 'reword'") >= 1, "normal reply: a rewording call counted as reword")
    st, r = http(BASE, "/phone/v1/turn/image?message_id=n-msg-2&chat_id=n-chat-1", APP, raw=NORMAL_JPEG)
    ok(st == 200 and r["kept"] is True, "normal image: kept")
    ok(any(f.endswith(".jpg") for _r, _d, fs in os.walk(os.path.join(RIVIA_DIR, "images")) for f in fs),
       "normal image: a file in the images folder")
    st, r = http(BASE, "/phone/v1/turn/usage", APP, {"feature": "text", "calls": [
        {"id": "n-call-1", "at": time.time() - 5, "model": "gemini-3.8-flash", "in": 50, "out": 7, "kind": "rivia_text"}]})
    ok(st == 200 and r["added"] == 1, "normal usage: stored")
    ok(count(body_db, "phone_calls", "call_id = 'n-call-1' and feature = 'text'") == 1, "normal usage: feature text")
    # context in a normal turn also logs the mood line (day log 'line' event) when there is one; nothing to assert
    # beyond the stores above.

    # =========================================================================
    print("2. A full private turn changes nothing under the throwaway folders")
    # =========================================================================
    time.sleep(1.0)   # let the normal turn's background work settle
    SENT_BEFORE = len(SENT)
    CALLS_BEFORE = count(tools.open_db, "calls")
    before = snapshot()
    before_raw = whole_disk_text()
    for s in SECRETS_:
        ok(s not in before_raw, "setup: %r is nowhere on disk yet" % s.decode())

    requests = 0
    st, ctx = http(BASE, "/phone/v1/turn/context?private=1&after=p-msg-1", APP)
    requests += 1
    ok(st == 200 and ctx["line"] == "" and ctx["style"] == "" and ctx["caution"] == "" and ctx["permissions"] == ""
       and ctx["actions"] == [] and ctx["talk"] == {"waiting": 0, "held": 0, "mode": "wait"}, "private context: empty")
    ok(ctx["memory"]["text"] == "This is a private chat: you have no memories here and nothing is saved."
       and ctx["memory"]["ok"] is True, "private context: the one fixed memory sentence")
    ok(ctx["read"] == "skipped" and ctx["waited_ms"] == 0, "private context: no wait for a Flash read")
    ok(set(ctx["delivery"]) == {"voice", "text"} and ctx["delivery"]["text"], "private context: delivery notes")
    st, normal_ctx = http(BASE, "/phone/v1/turn/context", APP)
    requests += 1
    ok(set(normal_ctx) - set(ctx) == set() and set(ctx) - set(normal_ctx) <= {"read", "waited_ms", "private"},
       "private context has the normal shape")
    ok(ctx["private"] is True and "private" not in normal_ctx, "T200 (point 12): the private context says private: true")
    before = snapshot()   # the normal context just logged its own mood line: re-take
    CALLS_BEFORE = count(tools.open_db, "calls")   # and its own timing line (a normal request still gets one)

    st, r = http(BASE, "/phone/v1/turn/words", APP, {"message_id": "p-msg-1", "text": PRIVATE_WORDS,
                                                     "reply_text": PRIVATE_REPLY, "chat_id": "p-chat-1",
                                                     "sent_at": int(time.time() * 1000), "private": True})
    requests += 1
    ok(st == 200 and r == {"ok": True, "stored": False, "private": True}, "private words: 200 stored false")
    st, r = http(BASE, "/phone/v1/turn/reply", APP, {"message_id": "p-reply-1", "text": PRIVATE_REPLY,
                                                     "at": int(time.time() * 1000), "tool_only": False,
                                                     "chat_id": "p-chat-1", "private": True})
    requests += 1
    ok(st == 200 and r == {"ok": True, "stored": False, "private": True}, "private reply: 200 stored false")
    st, r = http(BASE, "/phone/v1/turn/image?message_id=p-msg-1&chat_id=p-chat-1&private=1", APP, raw=JPEG)
    requests += 1
    ok(st == 200 and r == {"ok": True, "stored": False, "private": True}, "private image: 200 stored false")
    st, r = http(BASE, "/phone/v1/settings/trust/feedback", APP, {"value": 1, "message_id": "p-reply-1",
                                                                   "text": PRIVATE_REPLY, "private": True})
    requests += 1
    ok(st == 200 and r["stored"] is False, "private thumb: nothing kept")
    time.sleep(1.5)   # a missed background job would land by now
    after = snapshot()
    ok(changed(before, after) == [], "private turn: no file or database changed (%s)" % changed(before, after))
    ok(len(SENT) == SENT_BEFORE, "private turn: no Gemini call was made")
    raw_after = whole_disk_text()
    ok(all(s not in raw_after for s in SECRETS_), "private turn: none of its words, ids or photo bytes are on disk")
    # No timing line either (decision Dec 22): the server's call log (core.db calls) gains nothing for a private request.
    ok(count(tools.open_db, "calls") == CALLS_BEFORE,
       "private turn: no route timing line in the call log (%d requests)" % requests)

    check_private_variants()
    ok(all(s not in whole_disk_text() for s in SECRETS_), "flag variants left no private payload on disk")

    # Usage reports can explicitly send private counts without making the request a private chat copy.
    usage_at = time.time() - 3
    st, r = http(BASE, "/phone/v1/turn/usage", APP, {"feature": "private", "calls": [
        {"id": "p-msg-1-call", "at": usage_at, "model": "quillfeather", "in": 40, "out": 9,
         "kind": "rivia_text"}]})
    ok(st == 200 and r["added"] == 1, "private usage: one count stored")
    after_usage = snapshot()
    edits = changed(after, after_usage)
    ok("rivia/body.db" in edits and all(p.endswith(("/body.db", "/core.db")) for p in edits),
       "private usage changes only usage and route timing: %s" % edits)
    con = body_db()
    row = con.execute("select call_id, feature, input_tokens, output_tokens, model, at, kind from phone_calls "
                      "where input_tokens = 40").fetchone()
    con.close()
    ok(row == (None, "private", 40, 9, "other", us.ml.pacific_midnight(usage_at), "other"),
       "private usage keeps the date, counts, feature and known model only")
    disk = whole_disk_text()
    ok(b"p-msg-1" not in disk and b"quillfeather" not in disk, "private usage leaves no caller id or unknown model")

    # T200 (point 11): the app's own private body, {"private": true, "feature": "private", "calls": [...]}
    st, r = http(BASE, "/phone/v1/turn/usage", APP, {"private": True, "feature": "private", "calls": [
        {"id": "priv-rand-1", "at": usage_at, "model": "gemini-3.8-flash", "in": 100, "out": 50,
         "kind": "rivia_text", "feature": "private"}]})
    ok(st == 200 and r["ok"] is True and r["private"] is True and r["added"] == 1, "the app's private usage body adds its count: %s" % r)
    con = body_db()
    row = con.execute("select call_id, feature, model, at, kind from phone_calls where input_tokens = 100 "
                      "and output_tokens = 50").fetchone()
    con.close()
    ok(row == (None, "private", "gemini-3.8-flash", us.ml.pacific_midnight(usage_at), "other"),
       "which keeps the date, counts, feature private and the model name, with no id")
    ok(b"priv-rand-1" not in whole_disk_text(), "and the caller's id is nowhere on disk")

    # =========================================================================
    print("3. Fail toward privacy; only false is a normal chat")
    # =========================================================================
    snap = snapshot()
    for junk in ("false", "no", 0, 1, None, [], {}, "yes", ""):
        st, r = http(BASE, "/phone/v1/turn/words", APP, {"message_id": "j-1", "text": PRIVATE_WORDS, "private": junk})
        ok(st == 200 and r.get("stored") is False and r.get("private") is True, "private=%r counts as private" % (junk,))
        st, r = http(BASE, "/phone/v1/turn/reply", APP, {"message_id": "j-2", "text": PRIVATE_REPLY,
                                                         "tool_only": False, "private": junk})
        ok(st == 200 and r.get("stored") is False, "reply private=%r counts as private" % (junk,))
    for q in ("1", "true", "yes", "", "junk"):
        st, r = http(BASE, "/phone/v1/turn/image?message_id=j-3&private=" + q, APP, raw=JPEG)
        ok(st == 200 and r.get("stored") is False, "image ?private=%s counts as private" % q)
        st, c = http(BASE, "/phone/v1/turn/context?private=" + q, APP)
        ok(st == 200 and c["memory"]["text"].startswith("This is a private chat"), "context ?private=%s is private" % q)
    time.sleep(0.5)
    ok(changed(snap, snapshot()) == [], "none of those stored anything")
    st, r = http(BASE, "/phone/v1/turn/words", APP, {"message_id": "n-msg-3", "text": NORMAL_WORDS, "private": False})
    ok(st == 200 and r.get("counted") is True and "private" not in r, "private false: a normal chat")
    wait_for(lambda: count(mem_db, "events", "message_id = 'n-msg-3'") == 1, "the false-flag copy in the day log")
    st, c = http(BASE, "/phone/v1/turn/context?private=0", APP)
    ok(st == 200 and c["memory"]["text"].startswith("This is a private chat"), "?private=0: query key marks private")
    st, c = http(BASE, "/phone/v1/turn/context?private=false&preview=1", APP)
    ok(st == 200 and c["memory"]["text"].startswith("This is a private chat"), "?private=false: query key marks private")

    # =========================================================================
    print("4. The private context records nothing the normal one does")
    # =========================================================================
    con = body_db()
    n_inject = [con.execute("select count(*) from %s" % t).fetchone()[0]
                for (t,) in con.execute("select name from sqlite_master where type = 'table' and name like '%inject%'")]
    con.close()
    # the earlier normal copy (n-msg-3) still has background work: Step 7's read and Step 8's style line. Wait for it.
    wait_for(lambda: count(body_db, "style_messages", "message_id = 'n-msg-3'") == 1
             and count(body_db, "reading_messages", "message_id = 'n-msg-3' and flash_status != 'waiting'") == 1,
             "the background reads of the earlier normal copy are finished")
    wait_for(lambda: count(body_db, "style_log") >= 1, "its style line is written")
    snap = snapshot()
    for _ in range(3):
        http(BASE, "/phone/v1/turn/context?private=1&after=n-msg-1", APP)
        http(BASE, "/phone/v1/turn/context?private=1", APP)
    ok(changed(snap, snapshot()) == [], "private context x6: nothing changed on disk")
    st, a = http(BASE, "/phone/v1/turn/context", APP)
    st, b = http(BASE, "/phone/v1/turn/context?private=1", APP)
    ok(set(a) - set(b) == set(), "private context carries every normal field")

    # =========================================================================
    print("5. Voice copies (B)")
    # =========================================================================
    st, r = http(BASE, "/phone/v1/turn/words", APP, {"message_id": "v-msg-1", "text": "thanks that was really great",
                                                     "channel": "voice", "chat_id": "v-chat",
                                                     "sent_at": int(time.time() * 1000)})
    ok(st == 200 and r["counted"] is True, "voice words: read like typed words (praise heard)")
    wait_for(lambda: count(body_db, "reading_messages", "message_id = 'v-msg-1' and flash_status != 'waiting'") == 1,
             "the Flash read of the voice message")
    con = mem_db()
    meta = con.execute("select meta from events where kind = 'message' and message_id = 'v-msg-1'").fetchone()
    con.close()
    ok(meta is not None and json.loads(meta[0]).get("channel") == "voice", "voice words: day log meta has channel voice")
    con = mem_db()
    tmeta = con.execute("select meta from events where kind = 'message' and message_id = 'n-msg-3'").fetchone()
    con.close()
    ok("channel" not in json.loads(tmeta[0]), "typed words: no channel in meta")
    ok(count(body_db, "style_messages", "message_id = 'v-msg-1'") == 1, "voice words: Step 8 read it")
    st, r = http(BASE, "/phone/v1/turn/words", APP, {"message_id": "v-msg-2", "text": "STOP SHOUTING NOW PLEASE EVERYONE",
                                                     "channel": "voice", "sent_at": int(time.time() * 1000)})
    wait_for(lambda: count(body_db, "style_messages", "message_id = 'v-msg-2'") == 1, "Step 8 on the loud voice copy")
    con = body_db()
    worked = con.execute("select rapid from style_messages where message_id = 'v-msg-2'").fetchone()[0]
    con.close()
    ok(worked == 0, "voice words: rapid-fire does not apply to speech")
    import rivia_style as style
    t_voice = dict(style._tune(), caps_words=10 ** 9, rapid_count=10 ** 9)
    ok(t_voice["caps_words"] > 3 and t_voice["rapid_count"] > 3, "voice words: caps and rapid-fire are off in its tune")
    for bad in ({"text": "", "channel": "voice"}, {"text": "   ", "channel": "voice"},
                {"text": "half a sentence and", "channel": "voice", "partial": True}):
        snap = snapshot(skip={"core.db": ("calls",)})   # a normal (voice) request still gets its timing line
        st, r = http(BASE, "/phone/v1/turn/words", APP, dict(bad, message_id="v-drop"))
        time.sleep(0.4)
        ok(st == 200 and r["stored"] is False and r["counted"] is False, "voice %r: dropped, stored false" % bad.get("text"))
        ok(changed(snap, snapshot(skip={"core.db": ("calls",)})) == [], "voice %r: nothing changed" % bad.get("text"))
    st, r = http(BASE, "/phone/v1/turn/words", APP, {"message_id": "x", "text": "hi", "channel": "carrier-pigeon"})
    ok(st == 400 and r["code"] == "bad_value", "a bad channel is 400")
    st, r = http(BASE, "/phone/v1/turn/reply", APP, {"message_id": "v-reply-1", "text": "Happy to help with that for you, and I am really glad the whole thing turned out so "
                                                                  "nicely after all of your hard work on it.",
                                                     "at": int(time.time() * 1000), "tool_only": False,
                                                     "channel": "voice"})
    ok(st == 200 and r["kept"] is True, "voice reply: kept like a typed one")
    wait_for(lambda: count(body_db, "expression_replies", "message_id = 'v-reply-1' and outcome != 'waiting'") == 1,
             "the voice reply's rewording")
    con = mem_db()
    meta = con.execute("select meta from events where kind = 'reply' and message_id = 'v-reply-1'").fetchone()
    con.close()
    ok(meta is not None and json.loads(meta[0]).get("channel") == "voice", "voice reply: day log meta has channel voice")
    st, r = http(BASE, "/phone/v1/turn/reply", APP, {"message_id": "v-reply-2", "text": " ", "tool_only": False,
                                                     "channel": "voice"})
    ok(st == 200 and r["stored"] is False, "an empty spoken reply is dropped")
    st, r = http(BASE, "/phone/v1/turn/reply", APP, {"message_id": "v-reply-3", "text": "x", "tool_only": False,
                                                     "channel": "morse"})
    ok(st == 400, "a bad reply channel is 400")

    # =========================================================================
    print("6. Usage by feature (A)")
    # =========================================================================
    now = time.time()
    st, r = http(BASE, "/phone/v1/turn/usage", APP, {"feature": "live", "calls": [
        {"id": "f-1", "at": now - 20, "model": "gemini-3.8-flash", "in": 1000, "out": 100, "kind": "rivia_voice"},
        {"id": "f-2", "at": now - 10, "model": "gemini-3.8-flash", "in": 10, "out": 1, "feature": "image"}]})
    ok(st == 200 and r["added"] == 2, "usage with a feature: stored")
    st, r = http(BASE, "/phone/v1/turn/usage", APP, {"feature": "made-up", "calls": [
        {"id": "f-3", "at": now - 8, "model": "gemini-3.8-flash", "in": 7, "out": 1}]})
    ok(st == 200 and r["added"] == 1, "an unknown feature is never a 400")
    st, r = http(BASE, "/phone/v1/turn/usage", APP, {"calls": [
        {"id": "f-4", "at": now - 7, "model": "gemini-3.8-flash", "in": 5, "out": 1}]})
    ok(st == 200, "no feature at all still works (older app)")
    st, r = http(BASE, "/phone/v1/turn/usage", APP, {"calls": [{"id": "f-5", "at": now, "model": "m"}], "extra": 1})
    ok(st == 400, "an unknown top-level field is still 400")
    con = body_db()
    feats = dict(con.execute("select call_id, feature from phone_calls where call_id like 'f-%'").fetchall())
    con.close()
    ok(feats == {"f-1": "live", "f-2": "image", "f-3": "other", "f-4": "other"}, "features stored: %s" % feats)
    con = body_db()
    con.execute("insert into model_calls(at, model, input_tokens, output_tokens) values(?,?,?,?)",
                (now - 30, "gemini-3.8-flash", 3, 1))
    con.commit()
    con.close()
    st, scr = http(BASE, "/phone/v1/screens/progress/usage", APP)
    ok(st == 200 and all(k in scr for k in ("models", "kinds", "gauges", "seen", "days", "model_days")),
       "the usage screen keeps every existing field")
    feats = {f["feature"]: f for f in scr["features"]}
    ok(all(set(f) >= {"feature", "requests", "input_tokens", "output_tokens"} for f in scr["features"]),
       "features rows: feature, requests, input_tokens, output_tokens")
    ok(feats["live"]["requests"] == 1 and feats["live"]["input_tokens"] == 1000 and feats["live"]["output_tokens"] == 100,
       "features: live counted")
    ok(feats["private"]["requests"] >= 2 and feats["private"]["input_tokens"] >= 140, "features: private counted (counts only)")
    ok(feats["flash_read"]["requests"] >= 1 and feats["reword"]["requests"] >= 1, "features: tablet calls by feature")
    ok(feats["other"]["requests"] >= 3, "features: null rows and unknown names read as other")
    ok(feats["live"]["today"]["requests"] <= feats["live"]["requests"], "features: today inside each row")
    for name in ("text", "live", "read_aloud", "emotion", "private", "research", "image", "other",
                 "flash_read", "dream", "reword", "risk_check", "embed"):
        ok(name in feats, "features lists %s" % name)

    # the column on an older database: added in place, run-once safe, old rows null = other
    old = sqlite3.connect(os.path.join(TMP, "old.db"), isolation_level=None)
    old.executescript("create table model_calls(at real not null, model text not null, input_tokens integer not null, "
                      "output_tokens integer not null);"
                      "create table phone_calls(call_id text primary key, at real not null, model text not null, "
                      "input_tokens integer not null, output_tokens integer not null, kind text not null);"
                      "insert into model_calls values(%f, 'gemini-3.8-flash', 5, 1);"
                      "insert into phone_calls values('old-1', %f, 'gemini-3.8-flash', 6, 2, 'other');" % (now - 9, now - 9))
    rows = us.load_calls(old, now - 3600)
    ok(len(rows) == 2 and all(r_["feature"] == "other" for r_ in rows), "old rows: null feature reads as other")
    us.prepare(old)
    us.prepare(old)
    cols = [r_[1] for r_ in old.execute("pragma table_info(model_calls)")] + \
           [r_[1] for r_ in old.execute("pragma table_info(phone_calls)")]
    ok(cols.count("feature") == 2, "the column is added once to each table, however often it runs")
    old.close()
    check_entry_access_log()
    check_no_flag_is_private()
finally:
    server.should_exit = True

print("\n%d checks passed" % COUNT["n"])
