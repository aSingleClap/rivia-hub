"""Memory spec M1 (Jordan, Dec 3: "Yes"): the day log and the memory databases. Throwaway RIVIA_DIR and HOME; never
touches ~/rivia. Made-up messages only.
  1. today.db and memory.db open with their schemas; today.db is private (0600)
  2. the words copy logs his message and her reply before it; an edit replaces; her repeated reply is kept once;
     "remember" / "forget" orders are tagged
  3. Day Log off, RIVIA_MEMORY_LOG=0 or the words copy (6.3) off: nothing is logged; the route's answer is unchanged
  4. never raises, and a failure never prints his words
  5. search: finds by his words, best first; any character in his text is safe (no FTS syntax gets through)
  6. long-term memory search returns active memories only
  7. Drive backup: today.db and dream_archive are left out of the DB list, the .bak* copies and the snapshots
  8. counts() carries numbers only
  9. M2: her finished reply (the reply copy) is logged with its own id and chat; the cut copy in the next words copy
     doesn't add a second row; an old-style reply copy (no chat_id) still works
 10. M2: GET /phone/v1/screens/memory: the Memory Suite screen's data, numbers only, never an MCP tool
 11. Dec 6: POST /phone/v1/turn/image keeps a photo in images/<day>/<sha256>.jpg with an 'image' line in the day log;
     once per photo; JPEG only, at most 4 MB; nothing kept with the Day Log off; the dream reads it as his photo
    python test_memory.py
"""
import contextlib, io, json, os, secrets, stat, sys, tempfile, time

import _paths  # tests/_paths.py: the one place tests learn where the code is
_paths.add_code_to_path()
TMP = tempfile.mkdtemp()
DOT = os.path.join(TMP, "dot")
os.makedirs(DOT, mode=0o700)
os.environ.update(RIVIA_DIR=os.path.join(TMP, "rivia"), RIVIA_HOME=os.path.join(TMP, "rivia"), RIVIA_DOTDIR=DOT,
                  RIVIA_DB=os.path.join(TMP, "auth.db"), HOME=TMP, RIVIA_JWT_KEY=secrets.token_hex(32),
                  RIVIA_SIGNIN_CHECK="0", RIVIA_GOOGLE_TOKEN_PATH=os.path.join(DOT, "google_token.json"),
                  RIVIA_CODE_DIR=os.path.join(TMP, "code"), RIVIA_CLOUDFLARED_DIR=os.path.join(TMP, "cloudflared"))
for k in ("RIVIA_MEMORY_LOG", "RIVIA_TRUST_KILL"):
    os.environ.pop(k, None)
os.makedirs(os.environ["RIVIA_DIR"], exist_ok=True)

import rivia_memory as memory  # noqa: E402
import rivia_toggles as toggles  # noqa: E402
import rivia_trust_app as tapp  # noqa: E402

import rivia_normal as normal  # noqa: E402
import rivia_satisfaction as sat  # noqa: E402

_c = normal.db_open()
sat.rows(_c)   # makes body.db's trust tables, as the live tablet already has them
_c.close()

COUNT = {"n": 0}


def ok(cond, label):
    assert cond, label
    COUNT["n"] += 1


def rows():
    con = memory.today_open()
    try:
        return [dict(zip(("id", "at", "day", "kind", "chat_id", "message_id", "text", "meta"), r))
                for r in con.execute("select id, at, day, kind, chat_id, message_id, text, meta from events "
                                     "order by at, id")]
    finally:
        con.close()


def words(**body):
    return tapp.handle_words(body)


NOW_MS = int(time.time() * 1000)

# 1. schemas and privacy
con = memory.today_open()
tables = {r[0] for r in con.execute("select name from sqlite_master")}
con.close()
ok({"events", "events_fts"} <= tables, "today.db has the day log and its search index")
mode = stat.S_IMODE(os.stat(os.path.join(os.environ["RIVIA_DIR"], "today.db")).st_mode)
ok(mode == 0o600, "today.db is readable by its owner only")
con = memory.memory_open()
tables = {r[0] for r in con.execute("select name from sqlite_master")}
con.close()
ok({"memories", "memories_fts", "questions", "dream_reports", "changes"} <= tables, "memory.db has its tables")
ok(not toggles.runs("l9"), "the Day Log is off by default: installing it saves nothing")
ok(toggles.BY_ID["l9"]["title"] == "Day Log", "it is called the Day Log, not a numbered layer")
s, r = tapp.handle_words({"message_id": "m-0", "text": "saved only once Jordan switches it on"})
con = memory.today_open()
ok(s == 200 and con.execute("select count(*) from events").fetchone()[0] == 0, "default off: nothing logged")
con.close()
toggles.set_switch("l9", True, door="app_button", note="Jordan switches the day log on")
ok(toggles.runs("l9"), "switched on by hand, it runs")

# 2. logging through the real route
s, r = words(message_id="m-1", text="The new shift schedule starts Monday at the clinic",
             reply_text="Morning! How did you sleep?", sent_at=NOW_MS, reply_at=NOW_MS - 60_000, chat_id="chat-a")
ok(s == 200 and r["ok"] and set(r) == {"ok", "counted", "heard", "saved"}, "the route answers exactly as before")
rs = rows()
ok([x["kind"] for x in rs] == ["reply", "message"], "her reply first, then his message, in time order")
ok(rs[1]["text"].startswith("The new shift") and rs[1]["message_id"] == "m-1" and rs[1]["chat_id"] == "chat-a",
   "his message is kept word for word with its ids")
ok(rs[0]["message_id"] == "before:m-1" and abs(rs[1]["at"] - rs[0]["at"] - 60) < 1, "her reply keeps its own time")

s, r = words(message_id="m-1", text="The new shift schedule starts Tuesday at the clinic", sent_at=NOW_MS)
rs = rows()
ok(len(rs) == 2 and "Tuesday" in rs[1]["text"], "an edited message replaces the old words, no second row")

words(message_id="m-2", text="ok", reply_text="Morning! How did you sleep?", sent_at=NOW_MS + 1000)
ok(sum(1 for x in rows() if x["kind"] == "reply") == 1, "her reply repeated by the next copy is kept once")

words(message_id="m-3", text="Remember that Sam is my cousin, not my coworker", sent_at=NOW_MS + 2000)
words(message_id="m-4", text="actually forget what i said about the gym", sent_at=NOW_MS + 3000)
meta = {x["message_id"]: json.loads(x["meta"]) for x in rows() if x["kind"] == "message"}
ok(meta["m-3"] == {"order": "remember"} and meta["m-4"] == {"order": "forget"} and meta["m-2"] == {},
   "remember and forget orders are tagged for the dream")
ok(memory.order_in("I can't remember where I parked") is None, "remembering in passing is not an order")

s, r = words(message_id="m-5", text="hi", chat_id="x" * 81)
ok(s == 200 and [x for x in rows() if x["message_id"] == "m-5"][0]["chat_id"] is None, "an odd chat id is dropped")
s, r = words(message_id="m-6", text="hi", extra="nope")
ok(s == 400, "unknown fields are still refused")

# 3. the switches
before = len(rows())
toggles.set_switch("l9", False, door="app_button", note="test")
words(message_id="m-7", text="this should not be logged", sent_at=NOW_MS + 4000)
ok(len(rows()) == before, "Day Log off: nothing logged")
toggles.set_switch("l9", True, door="app_button", note="test")
os.environ["RIVIA_MEMORY_LOG"] = "0"
words(message_id="m-8", text="this should not be logged either", sent_at=NOW_MS + 5000)
ok(len(rows()) == before, "RIVIA_MEMORY_LOG=0: nothing logged")
os.environ.pop("RIVIA_MEMORY_LOG")
toggles.set_switch("l6.words", False, door="app_button", note="test")
s, r = words(message_id="m-9", text="nor this", sent_at=NOW_MS + 6000)
ok(s == 200 and len(rows()) == before and not toggles.runs("l9"), "words copy off: the Day Log waits, nothing logged")
toggles.set_switch("l6.words", True, door="app_button", note="test")
words(message_id="m-10", text="logging is back", sent_at=NOW_MS + 7000)
ok(len(rows()) == before + 1, "switched back on: logging resumes")

# 4. never raises, never prints his words
secret_words = "my very private sentence about the dentist"
err = io.StringIO()
real_open = memory.today_open
memory.today_open = lambda: (_ for _ in ()).throw(OSError("disk full: " + secret_words))
with contextlib.redirect_stderr(err):
    n = memory.log_words({"message_id": "m-11", "text": secret_words})
    s, r = words(message_id="m-12", text=secret_words)
memory.today_open = real_open
ok(n == 0 and s == 200 and r["ok"], "a broken day log never breaks the words copy")
ok(secret_words not in err.getvalue() and "OSError" in err.getvalue(), "the failure is logged by type, never by words")
ok(memory.log_words(None) == 0 and memory.log_words({"text": 5}) == 0, "odd bodies log nothing")

# 5. search
con = memory.today_open()
hits = memory.search_today(con, "when does the clinic shift start?")
ok(hits and "clinic" in hits[0]["text"], "search finds his message by its words")
for nasty in ('"', 'NEAR(a b)', 'clinic AND OR NOT', '*', "a' OR 1=1 --", "(((", "column:text", ""):
    memory.search_today(con, nasty)   # must not raise
ok(True, "no character in his text is read as search syntax")
ok(memory.fts_query("The THE the cat's cat") == '"the" OR "cat\'s" OR "cat"', "words are quoted, deduped, joined")
con.close()

# 6. long-term memory search
con = memory.memory_open()
t = time.time()
con.execute("insert into memories(kind, text, about, created_at, updated_at) values "
            "('person', 'Sam is his cousin.', 'sam', ?, ?)", (t, t))
con.execute("insert into memories(kind, text, about, status, created_at, updated_at) values "
            "('person', 'Sam is his coworker.', 'sam', 'replaced', ?, ?)", (t, t))
hits = memory.search_memories(con, "is Sam coming over?")
ok([h["text"] for h in hits] == ["Sam is his cousin."], "only active memories come back")
con.close()

# 7. Drive backup leaves the day log out
import rivia_gcal as gcal  # noqa: E402
rdir = os.environ["RIVIA_DIR"]
os.makedirs(os.path.join(rdir, "dream_archive"), exist_ok=True)
with open(os.path.join(rdir, "dream_archive", "2026-12-02.db"), "wb") as fh:
    fh.write(b"SQLite format 3\0")
with open(os.path.join(rdir, "today.db.bak-test-1"), "wb") as fh:
    fh.write(b"SQLite format 3\0")
names = gcal._backup_names()
ok("today" not in names and "memory" in names, "Drive backs up memory.db, never today.db")
ok(gcal._drive_name("memory") == "rivia-memory.db", "memory.db goes to Drive as rivia-memory.db")
baks = [k for k, _, _, _ in gcal.bak_items()]
ok(not any("today.db" in k for k in baks), "no .bak copy of today.db goes to the History Ledger")
code = [arc for arc, _ in gcal.archive_entries("code")]
ok(not any("dream_archive" in a or "today" in a for a in code), "the code archive carries no day log or archive")
ok(any("today.db" in x for x in gcal.NOT_BACKED_UP) and any("dream_archive" in x for x in gcal.NOT_BACKED_UP),
   "the not-backed-up list says so")

# 8. counts are numbers only
c = memory.counts()
ok(all(isinstance(v, int) for v in c.values()) and c["memories"] == 1 and c["archives"] == 1, "counts are numbers")

# 9. M2: her replies from the reply copy
import rivia_appraisal_app as aapp  # noqa: E402
before = len(rows())
long_reply = "That sounds like a long week. " * 80          # about 2,400 characters
s, r = aapp.handle_reply({"message_id": "her-1", "text": long_reply, "at": NOW_MS + 8000, "tool_only": False,
                          "chat_id": "chat-b"})
ok(s == 200 and r["ok"] and set(r) == {"ok", "kept", "outcome"}, "the reply copy answers exactly as before")
mine = [x for x in rows() if x["message_id"] == "her-1"]
ok(len(rows()) == before + 1 and mine and mine[0]["kind"] == "reply" and mine[0]["chat_id"] == "chat-b",
   "her finished reply is in the day log with her own id and the chat")
ok(len(mine[0]["text"]) == len(long_reply), "the whole reply is kept, not a cut copy")
words(message_id="m-20", text="yeah it really was", reply_text=long_reply[:1500], sent_at=NOW_MS + 9000)
ok(sum(1 for x in rows() if x["kind"] == "reply" and x["text"].startswith("That sounds like")) == 1,
   "the words copy's cut copy of her reply adds no second row")
words(message_id="m-21", text="and today too", reply_text="Brand new reply nobody copied yet.", sent_at=NOW_MS + 10000)
aapp.handle_reply({"message_id": "her-2", "text": "Brand new reply nobody copied yet.", "at": NOW_MS + 9500,
                   "tool_only": False})
r2 = [x for x in rows() if x["text"] == "Brand new reply nobody copied yet."]
ok(len(r2) == 1 and r2[0]["message_id"] == "her-2", "words copy first, reply copy second: one row, her own id")
s, r = aapp.handle_reply({"message_id": "her-3", "text": "Old app, no chat id.", "at": NOW_MS, "tool_only": False})
ok(s == 200 and any(x["message_id"] == "her-3" for x in rows()), "an old-style reply copy still works")
s, r = aapp.handle_reply({"message_id": "her-4", "text": "x", "at": NOW_MS, "tool_only": False, "nope": 1})
ok(s == 400, "unknown fields are still refused on the reply copy")
toggles.set_switch("l9", False, door="app_button", note="test")
n0 = len(rows())
aapp.handle_reply({"message_id": "her-5", "text": "Not while the Day Log is off.", "at": NOW_MS, "tool_only": False})
ok(len(rows()) == n0, "Day Log off: her replies aren't logged either")
toggles.set_switch("l9", True, door="app_button", note="test")

# 9b. Dec 4 fix: a new chat's first message gets its chat id from her reply
memory.BACKFILL_S = 15 * 60
words(message_id="m-30", text="hey rivia, new chat here", sent_at=NOW_MS + 60_000)
aapp.handle_reply({"message_id": "her-30", "text": "Hey! New chat, fresh start.", "at": NOW_MS + 70_000,
                   "tool_only": False, "chat_id": "chat-new"})
first = [x for x in rows() if x["message_id"] == "m-30"][0]
ok(first["chat_id"] == "chat-new", "the first message of a new chat gets the chat id from her reply")
words(message_id="m-31", text="second message", sent_at=NOW_MS + 80_000, chat_id="chat-new")
aapp.handle_reply({"message_id": "her-31", "text": "Second reply.", "at": NOW_MS + 90_000, "tool_only": False,
                   "chat_id": "chat-other"})
ok([x for x in rows() if x["message_id"] == "m-31"][0]["chat_id"] == "chat-new", "a chat id already there never changes")
words(message_id="m-32", text="an old message without a chat", sent_at=NOW_MS - 20 * 60_000)
aapp.handle_reply({"message_id": "her-32", "text": "A reply long after.", "at": NOW_MS - 4 * 60_000,
                   "tool_only": False, "chat_id": "chat-late"})
ok([x for x in rows() if x["message_id"] == "m-32"][0]["chat_id"] is None, "nothing is filled past 15 minutes")

# 10. GET /phone/v1/screens/memory
import rivia_memory_app as mapp  # noqa: E402
v = mapp.view()
ok(v["ok"] and v["on"] is True and set(v["counts"]) == {"today_events", "today_days", "memories", "open_questions",
                                                        "archives"}, "the screen's data: on, and the counts")
ok([x["id"] for x in v["steps"]] == ["M1", "M2", "M3", "M4", "M5", "M6"], "the six steps in the spec's order")
# Dec 5: each step says whether its switch runs now (LIVE or OFF on the app); "state" stays "built" for older app builds
import rivia_toggles as _tg  # noqa: E402
by_id = {x["id"]: x for x in v["steps"]}
ok(all(x["state"] == "built" for x in v["steps"]), "every step still says built, for app builds that don't read on")
ok(by_id["M4"]["switch"] == "l9.dream_live" and by_id["M4"]["on"] == _tg.runs("l9.dream_live") == v["saves_on"],
   "M4 is on exactly when 9.4 runs, and saves_on says the same")
ok(by_id["M6"]["switch"] is None and by_id["M6"]["on"] is True, "the memory screen has no switch: always on")
ok(all(by_id[i]["on"] == _tg.runs(by_id[i]["switch"]) for i in ("M1", "M2", "M3", "M5")), "the others follow their switches")
ok(v["dream_at"] == "03:30" and "Each night at 3:30 AM" in by_id["M3"]["what"]
   and "Each night at 3:30 AM" in _tg.NOTES["l9.dream"], "dream_at stays HH:MM; sentences use 12-hour time")
dumped = json.dumps(v)
ok("long week" not in dumped and "clinic" not in dumped, "the screen's data never carries a message")
ok([r.path for r in mapp.routes()] == ["/phone/v1/screens/memory", "/phone/v1/screens/memory/items",
                                      "/phone/v1/settings/memory/item", "/phone/v1/settings/memory/question",
                                      "/phone/v1/turn/image"],
   "the screen's routes (M6 and photos, piece 7 regrouped)")
import ast  # noqa: E402
src = open(_paths.src("rivia_memory_app.py")).read()
ok("mcp" not in {n.id for n in ast.walk(ast.parse(src)) if isinstance(n, ast.Name)} and "@mcp" not in src,
   "never an MCP tool")
server_src = open(_paths.src("rivia_server.py")).read()
ok("+ memory_routes()" in server_src and "rivia_memory_app.routes()" in server_src, "rivia_server hands it over as routes")

# 11. Dec 6: photos (Jordan: "Let's give rivia the ability you see my screen and images"; "Keep everywhere")
import asyncio  # noqa: E402
from starlette.applications import Starlette  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402
JPEG = b"\xff\xd8\xff\xe0" + b"made-up photo bytes" * 10
import rivia_server as _rs  # noqa: E402  the real server wraps every route (that is where a photo is bounded and checked)
img_client = TestClient(Starlette(routes=[_rs._logged_route(r_, "app_memory", "route.memory") for r_ in mapp.routes()]))
r = img_client.post("/phone/v1/turn/image?message_id=m-photo-1&chat_id=chat-p&at=%d" % NOW_MS, content=JPEG,
                    headers={"content-type": "image/jpeg"})
j = r.json()
import hashlib  # noqa: E402
sha = hashlib.sha256(JPEG).hexdigest()
day = memory._day(NOW_MS / 1000.0)
ok(r.status_code == 200 and j["kept"] and j["new"] and j["file"] == "%s/%s.jpg" % (day, sha), "a photo is kept by day and hash")
fpath = os.path.join(os.environ["RIVIA_DIR"], "images", day, sha + ".jpg")
ok(open(fpath, "rb").read() == JPEG, "the file is the photo, byte for byte")
ok(stat.S_IMODE(os.stat(fpath).st_mode) == 0o600, "and private (0600)")
ok("made-up" not in r.text, "the answer never carries the photo")
img_rows = [x for x in rows() if x["kind"] == "image"]
ok(len(img_rows) == 1 and img_rows[0]["text"] == memory.IMAGE_TEXT and img_rows[0]["chat_id"] == "chat-p" and
   json.loads(img_rows[0]["meta"]) == {"for": "m-photo-1", "file": j["file"], "bytes": len(JPEG)},
   "the day log says he sent a photo, with the file and his message")
r2 = img_client.post("/phone/v1/turn/image?message_id=m-photo-1&at=%d" % NOW_MS, content=JPEG)
ok(r2.json()["kept"] and r2.json()["new"] is False and len([x for x in rows() if x["kind"] == "image"]) == 1,
   "the same photo again is kept once")
ok(img_client.post("/phone/v1/turn/image?message_id=m-photo-2", content=b"GIF89a not a jpeg").status_code == 415,
   "JPEG only")
ok(img_client.post("/phone/v1/turn/image", content=JPEG).status_code == 400, "his message id is needed")
ok(img_client.post("/phone/v1/turn/image?message_id=m-big", content=JPEG + b"x" * memory.IMAGE_MAX).status_code == 413,
   "at most 4 MB")
ok(img_client.get("/phone/v1/turn/image").status_code == 405, "POST only")
_tg.set_switch("l9", False, door="app_button", note="test")
r3 = img_client.post("/phone/v1/turn/image?message_id=m-photo-3", content=JPEG + b"3")
ok(r3.status_code == 200 and r3.json()["kept"] is False and
   not os.path.exists(os.path.join(os.environ["RIVIA_DIR"], "images", day, hashlib.sha256(JPEG + b"3").hexdigest() + ".jpg")),
   "with the Day Log off nothing is kept")
_tg.set_switch("l9", True, door="app_button", note="test")
import rivia_dream as dream  # noqa: E402
ptext, _dropped = dream.prompt_text({"events": [{"id": 7, "at": NOW_MS / 1000.0, "kind": "image", "chat": "", "text": memory.IMAGE_TEXT,
                                       "order": None}], "moods": [], "memories": [], "questions": []})
ok("Jordan sent a photo" in ptext and "Rivia" not in ptext.split("[7]")[1].split("\n")[0].replace("her reply", ""),
   "the dream reads it as his photo, not her line")

# 12. Connectors part 2: log_tool, TOOL_MAX, l9 switch, and Earlier today recall
tool_secret = "private tool summary about the orthodontist appointment"
ok(memory.TOOL_MAX == 2000, "TOOL_MAX is 2000")
n_tool = memory.log_tool("hello", "hello_peek", "Checked hello dentist notes for Thursday.",
                         meta={"remember": "note", "label": "Hello"}, now=NOW_MS / 1000.0 + 120)
ok(n_tool == 1, "log_tool writes one kind='tool' row when l9 is on")
tool_rows = [x for x in rows() if x["kind"] == "tool"]
ok(len(tool_rows) == 1 and tool_rows[0]["text"] == "Checked hello dentist notes for Thursday."
   and json.loads(tool_rows[0]["meta"]) == {"connector": "hello", "tool": "hello_peek", "remember": "note", "label": "Hello"},
   "tool row carries text and connector/tool/remember/label meta")
long_tool = "Z" * 2500
ok(memory.log_tool("hello", "hello_peek", long_tool, meta={"remember": "details"}, now=NOW_MS / 1000.0 + 121) == 1,
   "log_tool truncates text at TOOL_MAX")
ok(len([x for x in rows() if x["kind"] == "tool"][-1]["text"]) == memory.TOOL_MAX, "tool text capped at TOOL_MAX")

_tg.set_switch("l9", False, door="app_button", note="test tool row off")
ok(memory.log_tool("hello", "hello_peek", "should not log when off", now=NOW_MS / 1000.0 + 122) == 0,
   "log_tool writes nothing when l9 is off")
_tg.set_switch("l9", True, door="app_button", note="test tool row back on")

err_tool = io.StringIO()
real_open_t = memory.today_open
memory.today_open = lambda: (_ for _ in ()).throw(OSError("disk error: " + tool_secret))
with contextlib.redirect_stderr(err_tool):
    n_err = memory.log_tool("hello", "hello_peek", tool_secret)
memory.today_open = real_open_t
ok(n_err == 0 and tool_secret not in err_tool.getvalue() and "OSError" in err_tool.getvalue(),
   "log_tool never raises and never prints tool text")

# context_view 'Earlier today' includes kind='tool' rows
words(message_id="m-dentist-q", text="Did you check my dentist notes?", sent_at=NOW_MS + 130_000)
ctx_tool = mapp.context_view("m-dentist-q", now=NOW_MS / 1000.0 + 131, record=False, limit=8000)
ok("Earlier today" in ctx_tool["text"] and "Checked hello dentist notes for Thursday." in ctx_tool["text"],
   "context_view Earlier today includes matching kind='tool' rows")

# 13. Outside-text taint: reply rows get after_untrusted + source ONLY while tainted (fake clock)
import rivia_taint as taint  # noqa: E402

taint.clear()
orig_taint_now = taint.NOW
T_BASE = NOW_MS / 1000.0 + 300.0
fake_clk = [T_BASE]
taint.NOW = lambda: fake_clk[0]
try:
    # Untainted reply: empty meta
    memory.log_reply({"message_id": "rep-clean", "text": "Untainted reply text.", "at": int(T_BASE * 1000)}, now=T_BASE)
    m_clean = json.loads([x for x in rows() if x["message_id"] == "rep-clean"][0]["meta"])
    ok(m_clean == {}, "untainted log_reply writes empty meta: %s" % m_clean)

    # Tainted reply from email: gets after_untrusted=True and source='email'
    taint.mark("email", now=T_BASE + 10.0)
    memory.log_reply({"message_id": "rep-tainted-email", "text": "Reply right after reading an email.",
                      "at": int((T_BASE + 20.0) * 1000)}, now=T_BASE + 20.0)
    m_email = json.loads([x for x in rows() if x["message_id"] == "rep-tainted-email"][0]["meta"])
    ok(m_email == {"after_untrusted": True, "source": "email"},
       "tainted log_reply tags after_untrusted=True and source='email': %s" % m_email)

    # His own message logged while tainted does NOT get after_untrusted
    memory.log_words({"message_id": "msg-during-taint", "text": "Sounds good, thanks.",
                      "reply_text": "Reply right after reading an email.",
                      "sent_at": int((T_BASE + 30.0) * 1000)}, now=T_BASE + 30.0)
    m_his = json.loads([x for x in rows() if x["message_id"] == "msg-during-taint"][0]["meta"])
    m_email_after_words = json.loads([x for x in rows() if x["message_id"] == "rep-tainted-email"][0]["meta"])
    ok(m_his == {} and m_email_after_words == {"after_untrusted": True, "source": "email"},
       "message rows stay untagged and words-copy dedup preserves reply after_untrusted meta")

    # Out-of-order: words copy inserts before:<mid> first, then log_reply arrives while tainted (calendar_invite)
    taint.mark("calendar_invite", now=T_BASE + 40.0)
    memory.log_words({"message_id": "msg-ooo", "text": "What did the invite say?",
                      "reply_text": "That invite says lunch at noon.",
                      "sent_at": int((T_BASE + 50.0) * 1000)}, now=T_BASE + 50.0)
    memory.log_reply({"message_id": "rep-ooo", "text": "That invite says lunch at noon.",
                      "at": int((T_BASE + 45.0) * 1000)}, now=T_BASE + 45.0)
    ooo_rows = [x for x in rows() if x["text"] == "That invite says lunch at noon."]
    ok(len(ooo_rows) == 1 and ooo_rows[0]["message_id"] == "rep-ooo"
       and json.loads(ooo_rows[0]["meta"]) == {"after_untrusted": True, "source": "calendar_invite"},
       "out-of-order reply_copy still attaches after_untrusted + calendar_invite to the single reply row")

    # Notification taint via fake clock with now=None (default clock path through aapp.handle_reply)
    fake_clk[0] = T_BASE + 100.0
    taint.mark("notification")
    ok(taint.notified_within() is True, "notified_within is True right after mark('notification')")
    # A later email mark in the same window overwrites since()['source'], but notified_within stays True
    fake_clk[0] = T_BASE + 110.0
    taint.mark("email")
    ok((taint.since() or {}).get("source") == "email" and taint.notified_within() is True,
       "notified_within stays True after a later email mark in the same window")
    fake_clk[0] = T_BASE + 120.0
    s_rn, r_rn = aapp.handle_reply({"message_id": "rep-notif", "text": "Reply after notification.",
                                    "at": int(fake_clk[0] * 1000), "tool_only": False})
    row_notif = [x for x in rows() if x["message_id"] == "rep-notif"][0]
    m_notif = json.loads(row_notif["meta"])
    ok(s_rn == 200 and r_rn.get("note_only") is True
       and row_notif["text"] == memory.NOTIFICATION_REPLY_NOTE
       and m_notif == {"after_untrusted": True, "source": "notification"},
       "handle_reply inside notification window (even after email mark) stores note only + notification source: %s"
       % m_notif)

    # A second note-only reply on the same day keeps its own row (not collapsed by head_hash)
    s_rn2, r_rn2 = aapp.handle_reply({"message_id": "rep-notif-2", "text": "Second reply after notification.",
                                      "at": int((fake_clk[0] + 10) * 1000), "tool_only": False})
    row_notif2 = [x for x in rows() if x["message_id"] == "rep-notif-2"]
    ok(s_rn2 == 200 and r_rn2.get("note_only") is True and len(row_notif2) == 1
       and row_notif2[0]["text"] == memory.NOTIFICATION_REPLY_NOTE,
       "a second notification reply on the same day keeps its own note-only row")

    # After 10 minutes from the notification mark (T_BASE + 100 + 600 = T_BASE + 700), notified_within goes False,
    # while the later email mark (at T_BASE + 110) is still tainted until T_BASE + 710!
    fake_clk[0] = T_BASE + 700.0
    ok(taint.notified_within() is False and taint.is_tainted() is True,
       "notified_within goes False after 10 min even while a later email taint is still active")
    memory.log_reply({"message_id": "rep-email-only-after", "text": "Email-only reply kept in full.",
                      "at": int(fake_clk[0] * 1000)})
    row_eo = [x for x in rows() if x["message_id"] == "rep-email-only-after"][0]
    ok(row_eo["text"] == "Email-only reply kept in full."
       and json.loads(row_eo["meta"]) == {"after_untrusted": True, "source": "email"},
       "after notification window expires, email-only taint keeps full text with email flag")

    # After both expire (T_BASE + 710), replies without the flag are clean again;
    # a late reply copy (15 min later) WITH after_notifications=True is still note-only!
    fake_clk[0] = T_BASE + 1000.0
    ok(taint.is_tainted() is False and taint.notified_within() is False,
       "after 10 min both taint and notified_within are False")
    memory.log_reply({"message_id": "rep-after-ttl", "text": "Reply after taint expired.",
                      "at": int(fake_clk[0] * 1000)})
    m_post = json.loads([x for x in rows() if x["message_id"] == "rep-after-ttl"][0]["meta"])
    ok(m_post == {}, "after 10 minutes on fake clock, log_reply writes clean empty meta again: %s" % m_post)

    memory.log_reply({"message_id": "rep-late-notif", "text": "Sensitive text sent 15 minutes late.",
                      "at": int((T_BASE + 100.0) * 1000), "after_notifications": True})
    row_late = [x for x in rows() if x["message_id"] == "rep-late-notif"][0]
    ok(row_late["text"] == memory.NOTIFICATION_REPLY_NOTE
       and json.loads(row_late["meta"]) == {"after_untrusted": True, "source": "notification"},
       "reply copy sent 15 min late with after_notifications=True is still note-only")

    # clear() resets notified_within too
    taint.mark("notification")
    ok(taint.notified_within() is True, "notified_within True before clear()")
    taint.clear()
    ok(taint.notified_within() is False and taint.is_tainted() is False, "clear() resets notified_within too")
finally:
    taint.clear()
    taint.NOW = orig_taint_now

# 14. T050 review fix: her reply in the words copy (reply_text, row "before:<his id>") is note-only after notifications
taint.clear()
orig_taint_now = taint.NOW
W_BASE = T_BASE + 5000.0
fake_clk = [W_BASE]
taint.NOW = lambda: fake_clk[0]


def wrow(mid):
    got = [x for x in rows() if x["message_id"] == mid]
    return (got[0]["text"], json.loads(got[0]["meta"] or "{}")) if len(got) == 1 else got


try:
    NOTE_META = {"after_untrusted": True, "source": "notification"}
    # (a) reply_after_notifications true, 15 min after the notification window
    taint.mark("notification", now=W_BASE)
    fake_clk[0] = W_BASE + 15 * 60.0
    ok(taint.notified_within() is False and taint.is_tainted() is False, "15 min later the notification window is over")
    s_w, r_w = words(message_id="w-late", text="Thanks, did I miss anything else?",
                     reply_text="Your Navy Federal alert says the deposit posted.",
                     reply_after_notifications=True, sent_at=int(fake_clk[0] * 1000))
    ok(s_w == 200 and r_w["ok"], "words copy with reply_after_notifications true is accepted: %s" % s_w)
    ok(wrow("before:w-late") == (memory.NOTIFICATION_REPLY_NOTE, NOTE_META),
       "late words copy with the flag keeps only the note for her reply: %s" % (wrow("before:w-late"),))
    ok(wrow("w-late")[0] == "Thanks, did I miss anything else?", "his own message text is unchanged")

    # (b) no flag, inside a notification window
    fake_clk[0] = W_BASE + 2000.0
    taint.mark("notification")
    ok(taint.notified_within() is True, "notification window active")
    words(message_id="w-inwin", text="Okay.", reply_text="Messages says your package arrives today.",
          sent_at=int(fake_clk[0] * 1000))
    ok(wrow("before:w-inwin") == (memory.NOTIFICATION_REPLY_NOTE, NOTE_META),
       "words copy with no flag inside a notification window keeps only the note: %s" % (wrow("before:w-inwin"),))
    taint.clear()

    # (c) no flag, email-only taint: full reply_text as before
    fake_clk[0] = W_BASE + 3000.0
    taint.mark("email")
    ok(taint.is_tainted() is True and taint.notified_within() is False, "email-only taint, no notification window")
    words(message_id="w-email", text="What did it say?", reply_text="Your Acme receipt arrived this morning.",
          sent_at=int(fake_clk[0] * 1000))
    ok(wrow("before:w-email")[0] == "Your Acme receipt arrived this morning.",
       "words copy after an email-only taint keeps her full reply text: %s" % (wrow("before:w-email"),))
    taint.clear()

    # (d) non-bool reply_after_notifications -> 400, and nothing logged
    for bad in ("yes", 1, 0, None, "true"):
        s_b, r_b = words(message_id="w-bad", text="hi", reply_text="hello", reply_after_notifications=bad)
        ok(s_b == 400 and r_b.get("ok") is False, "reply_after_notifications %r -> 400" % (bad,))
    ok(wrow("w-bad") == [] and wrow("before:w-bad") == [], "a rejected words copy logs nothing")
    s_b, r_b = words(message_id="w-bad2", text="hi", after_notifications=True)
    ok(s_b == 400, "after_notifications is not a words-copy key -> 400")

    # (e) SENTINEL: words copy carrying ZZ-SENTINEL-4471 in reply_text with reply_after_notifications true
    SENTINEL_W = "ZZ-SENTINEL-4471"
    fake_clk[0] = W_BASE + 4000.0
    s_s, r_s = words(message_id="w-sentinel", text="Got it.",
                     reply_text="Notification summary " + SENTINEL_W + " private.",
                     reply_after_notifications=True, sent_at=int(fake_clk[0] * 1000))
    ok(s_s == 200 and wrow("before:w-sentinel") == (memory.NOTIFICATION_REPLY_NOTE, NOTE_META),
       "sentinel words copy stored as the note only")
    checked_w, leaked_w = [], []
    for root, _, files in os.walk(os.environ["RIVIA_DIR"]):
        for fname in sorted(files):
            fpath = os.path.join(root, fname)
            checked_w.append(fname)
            if SENTINEL_W.encode("utf-8") in open(fpath, "rb").read():
                leaked_w.append(fpath)
    ok("today.db" in checked_w and not leaked_w,
       "SENTINEL %s from a words copy appears in zero files in RIVIA_DIR (%d files scanned, leaks=%s)"
       % (SENTINEL_W, len(checked_w), leaked_w))
finally:
    taint.clear()
    taint.NOW = orig_taint_now

# 15. T236: WEB_REPLY_NOTE ("[answered with a web search]")
ok(memory.WEB_REPLY_NOTE == "[answered with a web search]", "WEB_REPLY_NOTE has the fixed app v118 text")
ok(memory.is_web_reply_note(memory.WEB_REPLY_NOTE)
   and memory.is_web_reply_note("  [answered with a web search]\n")
   and not memory.is_web_reply_note("She said [answered with a web search] earlier.")
   and not memory.is_web_reply_note("[answered with a web search] extra"),
   "WEB_REPLY_NOTE matches only the whole text after strip()")

taint.clear()
orig_taint_now = taint.NOW
from datetime import datetime as _dt  # noqa: E402
WEB_T0 = _dt(2026, 12, 22, 12, 0, tzinfo=memory.TZ).timestamp()
fake_clk = [WEB_T0]
taint.NOW = lambda: fake_clk[0]
WEB_META = {"after_untrusted": True, "source": "outside_text"}


def event_full(mid):
    con_ = memory.today_open()
    try:
        got = con_.execute("select id, at, kind, chat_id, message_id, text, head_hash, meta from events "
                           "where message_id = ?", (mid,)).fetchall()
        return [dict(zip(("id", "at", "kind", "chat_id", "message_id", "text", "head_hash", "meta"), r)) for r in got]
    finally:
        con_.close()


try:
    # (a) Late reply copy after the 10-minute taint window is over (and with whitespace padding) is still marked
    taint.mark("outside_text", now=WEB_T0)
    fake_clk[0] = WEB_T0 + 20 * 60.0
    ok(taint.is_tainted() is False, "20 min later taint window has expired")
    memory.log_reply({"message_id": "web-late-1", "text": "  " + memory.WEB_REPLY_NOTE + "\n",
                      "at": int(WEB_T0 * 1000), "chat_id": "chat-web"}, now=fake_clk[0])
    rl = event_full("web-late-1")
    ok(len(rl) == 1 and rl[0]["text"] == memory.WEB_REPLY_NOTE
       and rl[0]["head_hash"] is None
       and json.loads(rl[0]["meta"]) == WEB_META,
       "late web-search reply is stored stripped, with no head_hash and outside_text meta: %s" % rl)

    # (b) Words copy repeating the last web-search reply does NOT create a second row
    s_rep, r_rep = tapp.handle_words({"message_id": "web-m-after-1", "text": "Thanks for checking that.",
                                      "reply_text": memory.WEB_REPLY_NOTE,
                                      "sent_at": int((WEB_T0 + 30) * 1000),
                                      "reply_at": int(WEB_T0 * 1000),
                                      "chat_id": "chat-web"}, now=fake_clk[0])
    ok(s_rep == 200 and r_rep["ok"], "words copy after web reply accepted")
    ok(event_full("before:web-m-after-1") == []
       and len([x for x in rows() if x["chat_id"] == "chat-web" and x["kind"] == "reply"]) == 1,
       "words copy repeating the last web-search reply adds no second reply row")

    # (c) Standalone reply_text path (late / untainted, after a user message): row is marked outside_text
    s_wt, r_wt = tapp.handle_words({"message_id": "web-m-2", "text": "What else did it say?",
                                    "reply_text": "  " + memory.WEB_REPLY_NOTE + " ",
                                    "sent_at": int((WEB_T0 + 120) * 1000),
                                    "chat_id": "chat-web"}, now=fake_clk[0])
    ok(s_wt == 200 and r_wt["ok"], "words copy with web reply_text accepted")
    rwt = event_full("before:web-m-2")
    ok(len(rwt) == 1 and rwt[0]["text"] == memory.WEB_REPLY_NOTE
       and rwt[0]["head_hash"] is None
       and json.loads(rwt[0]["meta"]) == WEB_META,
       "reply_text path marks WEB_REPLY_NOTE with outside_text and no head_hash: %s" % rwt)
    ok(json.loads(event_full("web-m-2")[0]["meta"]) == {}, "his own message stays untagged")

    # Out-of-order: reply_text arrives first (before:web-m-2), then reply copy arrives with her own id
    s_ooo, r_ooo = aapp.handle_reply({"message_id": "web-own-2", "text": memory.WEB_REPLY_NOTE,
                                      "at": int((WEB_T0 + 110) * 1000), "tool_only": False,
                                      "chat_id": "chat-web", "channel": "voice"}, now=fake_clk[0])
    ok(s_ooo == 200 and r_ooo["ok"], "out-of-order reply copy accepted")
    ok(event_full("before:web-m-2") == [] and len(event_full("web-own-2")) == 1
       and json.loads(event_full("web-own-2")[0]["meta"]) == {"after_untrusted": True, "channel": "voice",
                                                              "source": "outside_text"},
       "out-of-order reply copy upgrades before:<id> to her own id and keeps channel voice")

    # (d) Typed and voice web-search replies on the same day = two separate rows, with channel preserved
    s_t, r_t = aapp.handle_reply({"message_id": "web-typed-1", "text": memory.WEB_REPLY_NOTE,
                                  "at": int((WEB_T0 + 300) * 1000), "tool_only": False,
                                  "chat_id": "chat-web-2"}, now=fake_clk[0])
    s_v, r_v = aapp.handle_reply({"message_id": "web-voice-1", "text": memory.WEB_REPLY_NOTE,
                                  "at": int((WEB_T0 + 305) * 1000), "tool_only": False,
                                  "chat_id": "chat-web-2", "channel": "voice"}, now=fake_clk[0])
    rt_row, rv_row = event_full("web-typed-1"), event_full("web-voice-1")
    ok(s_t == 200 and s_v == 200 and len(rt_row) == 1 and len(rv_row) == 1
       and rt_row[0]["id"] != rv_row[0]["id"]
       and rt_row[0]["head_hash"] is None and rv_row[0]["head_hash"] is None
       and json.loads(rt_row[0]["meta"]) == WEB_META
       and json.loads(rv_row[0]["meta"]) == {"after_untrusted": True, "channel": "voice", "source": "outside_text"},
       "typed and voice web-search replies on the same day keep two separate rows with channel on voice")

    # (e) Same message_id again = one row, and existing "channel" stays even if resent without channel
    memory.log_reply({"message_id": "web-voice-1", "text": memory.WEB_REPLY_NOTE,
                      "at": int((WEB_T0 + 305) * 1000), "chat_id": "chat-web-2"}, now=fake_clk[0])
    rv_again = event_full("web-voice-1")
    ok(len(rv_again) == 1
       and json.loads(rv_again[0]["meta"]) == {"after_untrusted": True, "channel": "voice", "source": "outside_text"},
       "resending the same message_id keeps one row and preserves existing channel: %s" % rv_again)

    # Notification note: words copy repeating the last notification reply also adds no second row
    s_n1, _ = aapp.handle_reply({"message_id": "notif-dedup-1", "text": "Bank alert.",
                                 "at": int((WEB_T0 + 400) * 1000), "tool_only": False,
                                 "chat_id": "chat-notif-dedup", "after_notifications": True}, now=fake_clk[0])
    s_n2, _ = tapp.handle_words({"message_id": "notif-m-1", "text": "Okay thanks.",
                                 "reply_text": "Bank alert.", "reply_after_notifications": True,
                                 "sent_at": int((WEB_T0 + 410) * 1000), "reply_at": int((WEB_T0 + 400) * 1000),
                                 "chat_id": "chat-notif-dedup"}, now=fake_clk[0])
    ok(s_n1 == 200 and s_n2 == 200 and event_full("before:notif-m-1") == []
       and len([x for x in rows() if x["chat_id"] == "chat-notif-dedup" and x["kind"] == "reply"]) == 1,
       "words copy repeating the last notification reply adds no second row")

    # (f) Ordinary reply that mentions the words = unchanged (empty meta when untainted, head_hash set)
    ord_text = "The app shows [answered with a web search] when I look something up online."
    s_ord, _ = aapp.handle_reply({"message_id": "web-ord-1", "text": ord_text,
                                  "at": int((WEB_T0 + 500) * 1000), "tool_only": False,
                                  "chat_id": "chat-web-ord"}, now=fake_clk[0])
    r_ord = event_full("web-ord-1")
    ok(s_ord == 200 and len(r_ord) == 1 and r_ord[0]["head_hash"] is not None
       and json.loads(r_ord[0]["meta"]) == {},
       "ordinary reply mentioning the words keeps normal head_hash and empty meta when untainted")

    # (g) Earlier today never quotes WEB_REPLY_NOTE and doesn't let it use up a slot (even with many web notes)
    con_et = memory.today_open()
    for i in range(8):
        memory.add_event(con_et, "reply", memory.WEB_REPLY_NOTE,
                         at=WEB_T0 + 600 + i, message_id="web-et-spam-%d" % i,
                         chat_id="chat-web-et", meta=WEB_META, now=fake_clk[0])
    memory.add_event(con_et, "message", "Please compare the web search budget options for Alaska.",
                     at=WEB_T0 + 620, message_id="web-et-hit-1", chat_id="chat-web-et", now=fake_clk[0])
    memory.add_event(con_et, "reply", "Sure, I can compare the web search travel plans for Alaska.",
                     at=WEB_T0 + 625, message_id="web-et-hit-2", chat_id="chat-web-et", now=fake_clk[0])
    memory.add_event(con_et, "message", "Another web search note about Alaska flights.",
                     at=WEB_T0 + 630, message_id="web-et-hit-3", chat_id="chat-web-et", now=fake_clk[0])
    memory.add_event(con_et, "message", "web search?",
                     at=WEB_T0 + 640, message_id="web-et-ask", chat_id="chat-web-et", now=fake_clk[0])
    memory.add_event(con_et, "message", "online lookup?",
                     at=WEB_T0 + 650, message_id="web-ord-ask", chat_id="chat-web-ord", now=fake_clk[0])
    con_et.commit()
    con_et.close()
    ctx_web = mapp.context_view("web-et-ask", now=WEB_T0 + 641, record=False, limit=8000)
    ok("Earlier today" in ctx_web["text"], "Earlier today block is present for follow-up web search question")
    et_block = ctx_web["text"].split(mapp.EARLIER_TODAY_HEAD, 1)[1].split("\n\n", 1)[0]
    ok(all(line.split(": ", 1)[-1].strip() != memory.WEB_REPLY_NOTE for line in et_block.splitlines()),
       "Earlier today never quotes WEB_REPLY_NOTE: %s" % et_block)
    ok(ctx_web["counts"]["today"] == mapp.TODAY_HITS_MAX
       and "Alaska" in et_block,
       "WEB_REPLY_NOTE doesn't use up a slot — Earlier today still shows all %d next hits: %s"
       % (mapp.TODAY_HITS_MAX, et_block))
    ctx_ord = mapp.context_view("web-ord-ask", now=WEB_T0 + 651, record=False, limit=8000)
    ok(ord_text in ctx_ord["text"],
       "ordinary reply mentioning the words is still unchanged and quotable in Earlier today")
    # Notification note stays as it is (still eligible for Earlier today if matched)
    con_et2 = memory.today_open()
    memory.add_event(con_et2, "message", "notifications reading?",
                     at=WEB_T0 + 700, message_id="notif-et-ask", chat_id="chat-notif-et", now=fake_clk[0])
    con_et2.commit()
    con_et2.close()
    ctx_notif = mapp.context_view("notif-et-ask", now=WEB_T0 + 701, record=False, limit=8000)
    ok(memory.NOTIFICATION_REPLY_NOTE in ctx_notif["text"],
       "NOTIFICATION_REPLY_NOTE stays unchanged in Earlier today")
finally:
    taint.clear()
    taint.NOW = orig_taint_now

# T243: he takes a memory off the Memory page: today's lines that say the same are marked, nothing else, and nothing is deleted
con = memory.today_open()
con.execute("delete from events")
for i, line in enumerate(("Priya has your spare key.", "Tom waters the plants.", "The spare tire is flat.")):
    memory.add_event(con, "reply", line, at=time.time(), message_id="pa%d" % i, meta={"after_untrusted": True})
marked = lambda: [i for i, m in enumerate(r[0] for r in con.execute("select meta from events order by id")) if memory.PUT_AWAY in m]  # noqa: E731
ok(memory.put_away("Priya keeps his spare key.", "Priya keeps his spare key in a tin.") == 0 and marked() == [],
   "a change that only adds something: his old lines still hold")
ok(memory.put_away("Priya keeps his spare key.", "Tom keeps his spare key.") == 1 and marked() == [0], "changed: the line with the old word")
memory.add_event(con, "reply", "Priya has your spare key.", at=time.time(), message_id="pa0", meta={"after_untrusted": True})
ok(marked() == [0] and memory.put_away("He likes jazz.") == 0, "the same reply sent again keeps its mark; no line says it: nothing written")
gone = memory.forgotten(con)
ok(gone.hides("Priya has your spare key.", 1) and not gone.hides("Tom waters the plants.", 2) and not gone.hides("Priya called."),
   "only that line is left out, not every line with the name")
ok(gone.refuses("Priya keeps his spare key.", {1: 1.0}) and not gone.refuses("Priya keeps his spare key.", {1: 1.0, 2: 1.0})
   and not gone.refuses("Priya is a good friend.", {1: 1.0}), "a new memory of it from that line alone is refused; anything else isn't")
con.close()

print("test_memory: %d checks passed" % COUNT["n"])
