"""Going live (Jordan, Dec 4: "Yes go ahead with all of it"). Throwaway RIVIA_DIR and HOME; made-up data only.
  1. Layer 4 live: the body's pull reaches her mood through 4.6's cap (cause body, mood layer only); 4.10 off: nothing
  2. Layer 5 live: the trend's share reaches her mood (cause trend); repeated ticks correct, they don't pile up; 5.8 off
  3. Layer 6 live: what Jordan stepped her up to becomes plain permissions; core skills open only at level 2
  4. M4: a live dream saves memories in one go, archives and clears the day, keeps 3 nights, never saves a day twice
  5. M5 recall: a short memory block for the reply, related memories, earlier today, at most one question
  6. M6: forget, edit, delete a memory; drop a question; Jordan only, through the app routes
    python test_live.py
"""
import json, os, secrets, sys, tempfile, time
from datetime import datetime

import _paths  # tests/_paths.py: the one place tests learn where the code is
_paths.add_code_to_path()
TMP = tempfile.mkdtemp()
DOT = os.path.join(TMP, "dot")
os.makedirs(DOT, mode=0o700)
os.environ.update(RIVIA_DIR=os.path.join(TMP, "rivia"), RIVIA_HOME=os.path.join(TMP, "rivia"), RIVIA_DOTDIR=DOT,
                  RIVIA_DB=os.path.join(TMP, "auth.db"), HOME=TMP, RIVIA_JWT_KEY=secrets.token_hex(32),
                  RIVIA_SIGNIN_CHECK="0", RIVIA_GOOGLE_TOKEN_PATH=os.path.join(DOT, "google_token.json"),
                  GEMINI_API_KEY="test-key-not-real")
os.makedirs(os.environ["RIVIA_DIR"], exist_ok=True)

import baseline  # noqa: E402
import rivia_dream as dream  # noqa: E402
import rivia_emotion as emo  # noqa: E402
import rivia_live as live  # noqa: E402
import rivia_memory as memory  # noqa: E402
import rivia_memory_app as mapp  # noqa: E402
import rivia_normal as normal  # noqa: E402
import rivia_satisfaction as sat  # noqa: E402
import rivia_skills as sk  # noqa: E402
import rivia_toggles as tg  # noqa: E402

COUNT = {"n": 0}


def ok(cond, label):
    assert cond, label
    COUNT["n"] += 1


def rows(cause):
    con = emo.db_open()
    try:
        return con.execute("select layer, door, new_label from change_log where cause = ?", (cause,)).fetchall()
    finally:
        con.close()


NOW = time.time()

# 1. Layer 4 live
emo.write(0, 0, 0, cause="test start", door="code")
tg.set_switch("l9", True, door="app_button", note="test: the Day Log is on, as on the tablet")
ok(tg.runs("l4.live") and tg.runs("l5.live") and tg.runs("l6.live") and tg.runs("l9.recall"), "live switches on")
ok(not tg.runs("l9.dream_live"), "M4's switch is off until Jordan flips it")
r = live.body_tick({"dv": -0.2, "da": 0.12, "dd": 0.0}, {"dv": 0.0, "da": 0.0, "dd": 0.0})
body = rows("body")
ok(r is not None and r["wrote"] and body and all(x[0] == "mood" and x[1] == "code" for x in body),
   "the body's pull lands on her mood layer, by code")
ok(all("fear" not in (x[2] or "") for x in body), "never fear")
tg.set_switch("l4.live", False, door="app_button", note="test")
n = len(rows("body"))
ok(live.body_tick({"dv": -0.3, "da": 0.2, "dd": 0.0}, {"dv": 0, "da": 0, "dd": 0}) is None and len(rows("body")) == n,
   "4.10 off: nothing")
tg.set_switch("l4.live", True, door="app_button", note="test")

# 2. Layer 5 live
r = live.trend_tick((0.08, 0.0, 0.0), NOW)
ok(r["wrote"] and rows("trend") and rows("trend")[0][0] == "mood", "the trend's share lands on her mood")
con = emo.db_open()
s1 = live.trend_share(con, NOW)
con.close()
r2 = live.trend_tick((0.08, 0.0, 0.0), NOW + 1)
ok(abs(s1[0] - 0.08) < 0.01 and not r2["wrote"], "the same share again writes nothing: corrections, not a pile-up")
tg.set_switch("l5.live", False, door="app_button", note="test")
ok(live.trend_tick((0.2, 0, 0), NOW) is None, "5.8 off: nothing")
tg.set_switch("l5.live", True, door="app_button", note="test")

# 3. Layer 6 live
bcon = normal.db_open()
sat.rows(bcon)
sk.prepare(bcon)
for k in range(20):
    for j in range(5):
        sk._add(bcon, NOW - (k + 1) * 86400 + j, "conversation", "test", "c%d:%d" % (k, j), "hit", 1.0)
        sk._add(bcon, NOW - (k + 1) * 86400 + j, "instructions", "test", "i%d:%d" % (k, j), "hit", 1.0)
    sk._add(bcon, NOW - k * 3600, "satisfaction", "test", "s%d" % k, "hit", 1.0)
st = sk.tick(bcon, NOW, force=True)
conv = next(x for x in st["skills"] if x["skill"] == "conversation")
ok(conv["level"] >= 2 and conv["open_ready"] and not conv["opened"], "conversation reached level 2: ready to open")
ok(sk.for_line(bcon) == "", "nothing opened yet: no permissions")
try:
    sk.set_mode(bcon, "memory", 2, door="app_button")
    ok(False, "memory isn't earned")
except sk.SkillError as e:
    ok(e.code == "not_earned", "a core skill under level 2 can't be opened")
sk.set_mode(bcon, "conversation", 2, door="app_button")
ok(sk.for_line(bcon) == "", "speak up needs both conversation and instructions opened")
sk.set_mode(bcon, "instructions", 2, door="app_button")
sk.tick(bcon, NOW + 1, force=True)
ok(sk.for_line(bcon).startswith("You may speak up on your own"), "both opened: she may speak up")
tg.set_switch("l6.live", False, door="app_button", note="test")
ok(sk.for_line(bcon) == "", "6.10 off: no permissions")
tg.set_switch("l6.live", True, door="app_button", note="test")
bcon.close()

# 4. M4 live dream
tg.set_switch("l9", True, door="app_button", note="test")
tcon = memory.today_open()
DAY = NOW - 20 * 3600
e1 = memory.add_event(tcon, "message", "My sister Maya just started nursing school in Denver.", at=DAY, message_id="m1")
e2 = memory.add_event(tcon, "reply", "That's great news for her!", at=DAY + 20, message_id="r1")
tcon.close()
ANSWER = {"new": [{"text": "His sister Maya started nursing school in Denver.", "kind": "person", "about": "maya",
                   "happened": "", "confidence": 0.9, "source_event_ids": [e1]}],
          "updates": [], "replaces": [], "forgets": [],
          "questions": [{"text": "How's Maya liking nursing school?", "why": "follow up", "priority": 2,
                         "source_event_ids": [e1]}],
          "answered_questions": [], "report": ["Would keep: Maya's nursing school."],
          "reply_grades": [{"event_id": e2, "accurate": "yes", "on_instruction": "yes", "why": ""}],
          "tool_grades": [], "how_she_did": ["Warm and right."]}
baseline.HTTP = lambda m, u, b, k, timeout=120: {"status": "completed", "usage": {},
                                                  "steps": [{"type": "model_output",
                                                             "content": [{"type": "text", "text": json.dumps(ANSWER)}]}]}
out = dream.run(now=NOW)
mcon = memory.memory_open()
ok(out["status"] == "ok" and mcon.execute("select count(*) from memories").fetchone()[0] == 0,
   "9.4 off: still shadow, nothing saved")
mcon.close()
tg.set_switch("l9.dream_live", True, door="app_button", note="test: Jordan flips M4 on")
out = dream.run(now=NOW)
mcon = memory.memory_open()
ok(out["status"] == "ok" and out["counts"]["live"]["saved"] == 1 and out["counts"]["live"]["asked"] == 1,
   "9.4 on: one memory saved, one question queued")
mem = mcon.execute("select kind, text, about, status, source from memories").fetchone()
ok(mem[:4] == ("person", "His sister Maya started nursing school in Denver.", "maya", "active")
   and json.loads(mem[4])[0]["event_ids"] == [e1], "saved in her words, with ids (never his message)")
ok(mcon.execute("select mode from dream_reports order by id desc limit 1").fetchone()[0] == "live", "a live report")
mcon.close()
tcon = memory.today_open()
ok(tcon.execute("select count(*) from events").fetchone()[0] == 0, "the day log is cleared")
tcon.close()
arch = os.listdir(memory.archive_dir())
ok(len(arch) == 1 and arch[0].endswith(".db"), "it's archived first")
ac = memory.sqlite3.connect(os.path.join(memory.archive_dir(), arch[0]))
ok(ac.execute("select count(*) from events").fetchone()[0] == 2, "the archive holds the whole day")
ac.close()
out2 = dream.run(now=NOW + 60)
mcon = memory.memory_open()
ok(out2["status"] == "skipped" and mcon.execute("select count(*) from memories").fetchone()[0] == 1,
   "running again doesn't save the same day twice")
mcon.close()
tg.set_switch("l9.dream_live", False, door="app_button", note="test")
tcon = memory.today_open()
memory.add_event(tcon, "message", "a line while 9.4 is off", at=NOW + 100, message_id="m-off")
tcon.close()
dream._meta(dream.META_UPTO, NOW + 150)
ok(dream.settle()["cleared"] == 0, "9.4 off: settle never clears, even with a saved point")
tg.set_switch("l9.dream_live", True, door="app_button", note="test")
for d in ("2026-11-01", "2026-11-02", "2026-11-03"):
    open(os.path.join(memory.archive_dir(), d + ".db"), "wb").close()
memory.today_open().close()
dream._meta(dream.META_UPTO, NOW + 120)
dream.settle()
ok(len(os.listdir(memory.archive_dir())) == 3, "only the last 3 nights are kept")

# 5. M5 recall
tcon = memory.today_open()
memory.add_event(tcon, "message", "Maya called me about her first exam", at=NOW + 200, message_id="m2")
tcon.close()
ctx = mapp.context_view("m2", now=NOW + 210, limit=8000)   # current phones send 8000 (older ones may lose a hit: accepted)
ok(ctx["on"] and "His sister Maya started nursing school" in ctx["text"], "her memory goes into the reply")
ok("How's Maya liking nursing school?" in ctx["text"] and ctx["counts"]["question"] == 1,
   "one queued question, offered only if he's just chatting")
ctx2 = mapp.context_view("m2", now=NOW + 220)
ok(ctx2["counts"]["question"] == 0, "the same question isn't offered again within half an hour")
ok(mapp.context_view("m2", now=NOW + 230, record=False)["counts"]["question"] == 0, "a preview changes nothing")
tg.set_switch("l9.recall", False, door="app_button", note="test")
ok(mapp.context_view("m2")["text"] == "", "9.3 off: nothing")
tg.set_switch("l9.recall", True, door="app_button", note="test")

# 5b. Dec 4: what Jordan tells her about herself, and the facts that are always true
ok(ctx["text"].startswith(mapp.SELF_FACTS), "the always-true facts about herself come first")
ok("not on the tablet" in mapp.SELF_FACTS and "Gemini" in mapp.SELF_FACTS, "she runs on Gemini, not the tablet")
ok(("only read things" in mapp.SELF_FACTS or ("reading tools" in mapp.SELF_FACTS and "acting tool" in mapp.SELF_FACTS))
   and "can't open files, change settings, restart or fix anything"
   in mapp.SELF_FACTS, "Dec 4: she knows her tools and says she can't when asked to change or fix things")
ok("sends a photo or a screenshot" in mapp.SELF_FACTS and "say what you actually see" in mapp.SELF_FACTS,
   "Dec 6: she knows she can see the photos and screenshots Jordan sends")
mcon = memory.memory_open()
mcon.execute("insert into memories(kind, text, created_at, updated_at) values ('self', ?, ?, ?)",
             ("She exists to understand Jordan, not to impress him.", NOW, NOW))
mcon.close()
ctx3 = mapp.context_view("m2", now=NOW + 4000, record=False, limit=8000)
t3 = ctx3["text"]
ok("What Jordan has told you about yourself" in t3 and "She exists to understand Jordan" in t3
   and t3.index("about yourself (trust") < t3.index("What you remember about him") and ctx3["counts"]["self"] == 1,
   "what he told her about herself has its own heading, before what she knows about him")
ok(t3.count("She exists to understand Jordan") == 1, "a self memory isn't repeated under his heading")
mcon = memory.memory_open()
mcon.execute("delete from memories where kind = 'self'")   # the memory screen checks below use the one Maya memory
mcon.close()

# 6. M6
v = mapp.items_view()
mid = v["memories"][0]["id"]
qid = v["questions"][0]["id"]
ok(mapp.handle_item({"id": mid, "action": "edit", "text": "Maya, his sister, is in nursing school."})[0] == 200
   and mapp.items_view()["memories"][0]["text"] == "Maya, his sister, is in nursing school.", "edit")
ok(mapp.handle_item({"id": mid, "action": "nope"})[0] == 400, "unknown actions refused")
ok(mapp.handle_question({"id": qid, "action": "drop"})[0] == 200 and mapp.items_view()["questions"] == [], "drop")
ok(mapp.handle_item({"id": mid, "action": "forget"})[0] == 200 and mapp.items_view()["memories"] == [], "forget")
ok(mapp.handle_item({"id": mid, "action": "delete"})[0] == 200, "delete")
mcon = memory.memory_open()
ok(mcon.execute("select count(*) from memories where id = ?", (mid,)).fetchone()[0] == 0, "deleted is really gone")
ok(mcon.execute("select action from changes where memory_id = ? order by id", (mid,)).fetchall()[-1][0] == "delete",
   "the change log keeps that it happened, not what it said")
mcon.close()
ok([r.path for r in mapp.routes()] == ["/phone/v1/screens/memory", "/phone/v1/screens/memory/items",
                                       "/phone/v1/settings/memory/item", "/phone/v1/settings/memory/question",
                                       "/phone/v1/turn/image"], "the M6 and photo routes")

print("test_live: %d checks passed" % COUNT["n"])
