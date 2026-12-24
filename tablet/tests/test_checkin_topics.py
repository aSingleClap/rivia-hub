"""Phase 2a S2: check-in topics from design 7.8 (mind/rivia_reading.py -> core/rivia_speak.py).

Verifies:
  1. A 7.8 "ask" enqueues one checkin topic with observation topic (<=120 chars) and one-line why (<=200 chars).
  2. A second 7.8 "ask" while one checkin topic is waiting adds nothing; once told, a later ask enqueues again.
  3. A waiting non-checkin topic (routine/goal) does not block a checkin topic.
  4. Non-ask 7.8 outcomes (weak signal, self-report, shelved, daily cap) enqueue nothing.
  5. Switch l7.8 (or parent l7) off enqueues nothing across take(), store_flash(), and judge().
  6. Enqueue failure (rivia_speak.enqueue or routines._open_rw raising) logs to stderr and never breaks reading.
  7. Off-normal baseline ask produces a specific one-line why; never empty/generic; never leaks typed text.
  8. Empty/generic guard in _enqueue_checkin refuses blank question or missing trigger/off reason.
  9. A question counts as asked only once its own talk item was really told; his next message within 3 hours is the
     answer, and a brush-off keeps that same question away for 7 days. Every step runs in its own process (a restart
     in between).
 10. Not told (waiting, ignored or dropped) = never asked, so nothing he says is an answer.
 11. An agent-job line (also source 'checkin') is never taken for a question, told or waiting.
 12. Only his NEXT message, only within 3 hours of her asking, only when it was sent after she asked.
 13. An answer changes nothing else: not her mood, not his patterns. A resend or an edit never leaves two answers.
 14. The view says which questions she really asked. A question held over from yesterday counts toward today's limit.
 15. One unclear message is judged twice (before and after the quick read) but gives one question, which counts once.
 16. After a yes or a no the same question (the same words) doesn't come back that day.
 17. Switching 7.8 or Layer 7 off drops the question that waits (not an agent-job line), also when it's on again after.

Throwaway temp HOME/RIVIA_DIR/RIVIA_DOTDIR/RIVIA_DB/RIVIA_ADMIN_TOKEN_PATH for the whole run.
    python test_checkin_topics.py
"""
import io
import os
import sqlite3
import tempfile
from contextlib import redirect_stderr
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import _paths  # tests/_paths.py: the one place tests learn where the code is
_paths.add_code_to_path()

TMP = tempfile.mkdtemp(prefix="rivia-checkin-")
DOT = os.path.join(TMP, "dot")
RIVIA = os.path.join(TMP, "rivia")
os.makedirs(DOT, mode=0o700)
os.makedirs(RIVIA)

os.environ.update(
    HOME=TMP,
    RIVIA_DIR=RIVIA,
    RIVIA_HOME=RIVIA,
    RIVIA_DOTDIR=DOT,
    RIVIA_DB=os.path.join(TMP, "auth.db"),
    RIVIA_ADMIN_TOKEN_PATH=os.path.join(DOT, "admin.token"),
    RIVIA_NRC_LEXICON=os.path.join(TMP, "none.txt"),
    RIVIA_TRUST_KILL="0",
)
for _k in ("RIVIA_CONNECTORS_DIR", "RIVIA_APPS_DIR", "GEMINI_API_KEY"):
    os.environ.pop(_k, None)

import baseline  # noqa: E402
import rivia_reading as rd  # noqa: E402
import rivia_routines as routines  # noqa: E402
import rivia_speak as speak  # noqa: E402
import rivia_toggles as toggles  # noqa: E402

NY = ZoneInfo("America/New_York")
COUNT = {"n": 0}


def ok(cond, label):
    assert cond, label
    COUNT["n"] += 1
    print("  ok ·", label)


LEXF = Path(TMP) / "lex.txt"
LEXF.write_text(
    "term\tvalence\tarousal\tdominance\n"
    "great\t0.9\t0.4\t0.5\n"
    "thanks\t0.7\t0.0\t0.2\n"
    "good\t0.8\t0.1\t0.4\n"
    "tired\t-0.6\t-0.6\t-0.4\n"
    "wrong\t-0.7\t0.3\t0.0\n"
    "ugh\t-0.7\t0.4\t-0.2\n"
    "annoying\t-0.8\t0.6\t0.0\n"
    "plan\t0.1\t0.0\t0.3\n"
    "work\t-0.1\t0.2\t0.2\n",
    encoding="utf-8",
)
LEX = baseline.Lexicon(LEXF)
rd.CALENDAR = lambda a, b: []
T = rd.code_tune()


def ts(y, mo, d, h, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=NY).timestamp()


def fresh_body_db():
    con = sqlite3.connect(os.path.join(tempfile.mkdtemp(dir=TMP), "body.db"), isolation_level=None)
    return rd.prepare(con)


def reset_talk_queue():
    path = routines.db_path()
    if os.path.exists(path):
        os.remove(path)
    for f in (toggles.path(), toggles.log_path()):
        if os.path.exists(f):
            os.remove(f)


def talk_rows():
    path = routines.db_path()
    if not os.path.isfile(path):
        return []
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    try:
        if not con.execute("select 1 from sqlite_master where type='table' and name='talk_queue'").fetchone():
            return []
        return [dict(r) for r in con.execute("select * from talk_queue order by id").fetchall()]
    finally:
        con.close()


# ── 1. A 7.8 ask enqueues one checkin topic with topic and one-line why ──
print("1. 7.8 ask enqueues one checkin topic")
reset_talk_queue()
con = fresh_body_db()
at1 = ts(2026, 12, 15, 12, 0)
SECRET = "SecretPrivateTokenXYZ"
rd.take(
    {"message_id": "m1", "text": "ugh annoying ugh " + SECRET, "sent_at": at1 * 1000},
    con=con, now=at1, tune=T, lex=LEX,
)
rows = talk_rows()
asks = rd.log_rows(con, 0, ("would_ask",))
ok(len(asks) == 1, "7.8 logged one would_ask")
ok(len(rows) == 1, "exactly one talk_queue row enqueued")
row = rows[0]
ok(row["source"] == "checkin" and row["status"] == "waiting" and row["ignored_at"] is None,
   "row is waiting with source='checkin'")
ok(bool(row["source_id"]) and row["untrusted"] == 0, "row has non-empty source_id and untrusted=0")
ok(row["topic"] == asks[0]["question"] and 1 <= len(row["topic"]) <= 120 and "\n" not in row["topic"],
   "topic is the 7.8 observation question (<=120 chars, single line): %r" % row["topic"])
ok(1 <= len(row["why"]) <= 200 and "\n" not in row["why"] and "\r" not in row["why"],
   "why is a single non-empty line <=200 chars: %r" % row["why"])
ok("heavier words" in row["why"].lower() and "little baseline data" in row["why"].lower(),
   "why explains what prompted the ask (not generic small talk)")
ok(SECRET not in row["topic"] and SECRET not in row["why"] and SECRET not in row["source_id"],
   "typed message text never leaks into talk_queue")
ok(speak._summary() == (1, 0), "rivia_speak sees 1 waiting topic")

# ── 2. A second ask while one waits adds nothing; after told, next ask enqueues ──
print("2. at most one waiting checkin topic at a time")
at2 = ts(2026, 12, 15, 12, 10)
rd.take(
    {"message_id": "m2", "text": "ugh annoying wrong ugh", "sent_at": at2 * 1000},
    con=con, now=at2, tune=T, lex=LEX,
)
ok(len(rd.log_rows(con, 0, ("would_ask",))) == 2, "7.8 still logged its second ask (decision unchanged)")
ok(len(talk_rows()) == 1, "second ask while one waits adds nothing to talk_queue")

# Read/tell the waiting checkin via rivia_speak.read_waiting()
read = speak.read_waiting(now=at2 + 60)
ok(len(read) == 1 and read[0]["source"] == "checkin" and read[0]["topic"] == row["topic"]
   and read[0]["why"] == row["why"], "read_waiting returns the checkin topic and marks it told")
ok(speak._summary() == (0, 0), "queue is empty after read_waiting")

# Next day: another ask CAN enqueue now that none is waiting
at3 = ts(2026, 12, 16, 12, 0)
rd.take(
    {"message_id": "m3", "text": "ugh annoying ugh", "sent_at": at3 * 1000},
    con=con, now=at3, tune=T, lex=LEX,
)
waiting_checkins = [r for r in talk_rows() if r["source"] == "checkin" and r["status"] == "waiting"]
ok(len(waiting_checkins) == 1 and waiting_checkins[0]["id"] != row["id"],
   "once the prior checkin is told, a new 7.8 ask enqueues a fresh checkin topic")

# An IGNORED check-in is still open (held until Jordan asks): it blocks a new one too (Claude Code, Dec 18).
speak.acknowledge("ignored", [waiting_checkins[0]["id"]], now=at3 + 60)
at4 = ts(2026, 12, 17, 12, 0)
rd.take(
    {"message_id": "m4", "text": "ugh annoying ugh", "sent_at": at4 * 1000},
    con=con, now=at4, tune=T, lex=LEX,
)
ok(len([r for r in talk_rows() if r["source"] == "checkin" and r["status"] == "waiting"]) == 1,
   "an ignored (held) check-in still blocks a new check-in topic")
con.close()

# ── 3. Waiting non-checkin topic does not block a checkin topic ──
print("3. non-checkin waiting topics do not block checkin")
reset_talk_queue()
con = fresh_body_db()
at = ts(2026, 12, 15, 13, 0)
speak.enqueue("Daily summary ready", "morning routine", "routine", "r1", now=at)
rd.take(
    {"message_id": "nc1", "text": "ugh annoying ugh", "sent_at": at * 1000},
    con=con, now=at, tune=T, lex=LEX,
)
rows = talk_rows()
ok([r["source"] for r in rows] == ["routine", "checkin"],
   "checkin topic enqueues alongside an existing waiting routine topic")
con.close()

# ── 4. Non-ask 7.8 outcomes enqueue nothing ──
print("4. weak signals, self-reports, shelved topics, and daily cap enqueue nothing")
reset_talk_queue()
con = fresh_body_db()
at = ts(2026, 12, 15, 14, 0)
rd.take({"message_id": "w1", "text": "plan work", "sent_at": at * 1000}, con=con, now=at, tune=T, lex=LEX)
rd.take({"message_id": "s1", "text": "I'm so tired", "sent_at": (at + 60) * 1000},
        con=con, now=at + 60, tune=T, lex=LEX)
ok(talk_rows() == [] and not os.path.exists(routines.db_path()),
   "weak signal and self-report enqueue nothing and do not create routines.db")

# Shelved topic
rd._log(con, "would_ask", at + 70, {"question": "q"}, "day_off", "day_off:valence:down")
speak.enqueue("q", "why", "checkin", "day_off:valence:down:%d" % int(at + 70), now=at + 70)
speak.acknowledge("told", [talk_rows()[-1]["id"]], now=at + 90)
ok(rd.answer_last_ask(con, "drop it", at + 120, at + 120) == "brushed_off", "a told question is brushed off")
rd.take({"message_id": "sh1", "text": "ugh annoying ugh", "sent_at": (at + 180) * 1000},
        con=con, now=at + 180, tune=T, lex=LEX)
ok(len(talk_rows()) == 1 and rd.log_rows(con, 0, ("skip_ask",)), "shelved topic enqueues nothing")
con.close()

# ── 5. Switch l7.8 off (and parent l7 off) -> nothing enqueued ──
print("5. switch l7.8 off -> nothing enqueued")
reset_talk_queue()
con = fresh_body_db()
toggles.set_switch("l7.8", False, door="app_button")
at = ts(2026, 12, 15, 15, 0)
rd.take({"message_id": "off1", "text": "ugh annoying ugh", "sent_at": at * 1000},
        con=con, now=at, tune=T, lex=LEX)
ok(talk_rows() == [] and not os.path.exists(routines.db_path()),
   "l7.8 off: take() enqueues nothing and does not create routines.db")

# Even calling judge() or store_flash() directly while l7.8 is off must not enqueue
res = rd.judge(con, now=at, tune=T, message_id="off1")
ok(res and res.get("asked") is True, "direct judge() decision logic itself is unchanged")
ok(talk_rows() == [] and not os.path.exists(routines.db_path()),
   "l7.8 off: direct judge() still enqueues nothing")

rd.store_flash(con, "off1", {"v": -0.9, "a": 0.2, "d": -0.2}, "ok", now=at + 10, tune=T)
ok(talk_rows() == [] and not os.path.exists(routines.db_path()),
   "l7.8 off: store_flash() enqueues nothing")

# Parent l7 off (with l7.8 itself left True) also stops check-in enqueuing
toggles.set_switch("l7.8", True, door="app_button")
toggles.set_switch("l7", False, door="app_button")
rd.take({"message_id": "off2", "text": "ugh annoying ugh", "sent_at": (at + 60) * 1000},
        con=con, now=at + 60, tune=T, lex=LEX)
ok(talk_rows() == [] and not os.path.exists(routines.db_path()),
   "parent l7 off: enqueues nothing")
con.close()

# ── 6. Enqueue failure logs and carries on (never breaks reading) ──
print("6. enqueue failure does not break reading")
reset_talk_queue()
con = fresh_body_db()
at = ts(2026, 12, 15, 16, 0)
err_buf = io.StringIO()
_real_enqueue = speak.enqueue


def _enqueue_then_fail(*args, **kwargs):
    # Write the row through the caller's connection FIRST, then fail: proves the transaction is rolled back
    # (Codex review of T113), not just that nothing was written.
    _real_enqueue(*args, **kwargs)
    raise RuntimeError("talk queue unavailable")


with patch.object(speak, "enqueue", side_effect=_enqueue_then_fail), redirect_stderr(err_buf):
    row = rd.take(
        {"message_id": "f1", "text": "ugh annoying ugh", "sent_at": at * 1000},
        con=con, now=at, tune=T, lex=LEX,
    )
ok(row is not None and row["message_id"] == "f1", "take() still returns the stored reading row when enqueue raises")
ok(len(rd.log_rows(con, 0, ("would_ask",))) == 1, "would_ask was still logged in body.db")
ok("enqueue failed" in err_buf.getvalue() and "RuntimeError" in err_buf.getvalue(),
   "enqueue failure is logged to stderr: %r" % err_buf.getvalue().strip())
ok(talk_rows() == [], "the row written before the failure was rolled back (no partial talk_queue row)")

err_buf2 = io.StringIO()
with patch.object(routines, "_open_rw", side_effect=OSError("disk full")), redirect_stderr(err_buf2):
    row2 = rd.take(
        {"message_id": "f2", "text": "ugh annoying ugh", "sent_at": (at + 60) * 1000},
        con=con, now=at + 60, tune=T, lex=LEX,
    )
ok(row2 is not None and row2["message_id"] == "f2" and "OSError" in err_buf2.getvalue(),
   "routines._open_rw failure is logged and never breaks reading")
con.close()

# ── 7. Off-normal baseline ask produces specific why ──
print("7. off-normal baseline ask has specific one-line why")
reset_talk_queue()
con = fresh_body_db()
day0 = datetime(2026, 11, 1, tzinfo=NY)
LONG = "thanks that plan looks good I will head out after breakfast and then do the store run"
for i in range(15):
    d = day0 + timedelta(days=i)
    for k in range(2):
        t_at = d.replace(hour=10 + k).timestamp()
        rd.take(
            {"message_id": "b%d_%d" % (i, k), "text": LONG, "sent_at": t_at * 1000,
             "reply_at": (t_at - 60) * 1000},
            con=con, now=t_at, tune=T, lex=LEX,
        )
# Now send 3 clipped, slow messages to go well off normal
t_off = (day0 + timedelta(days=16)).replace(hour=13).timestamp()
for k in range(3):
    tk = t_off + k * 600
    rd.take(
        {"message_id": "offn%d" % k, "text": "ugh", "sent_at": tk * 1000, "reply_at": (tk - 1800) * 1000},
        con=con, now=tk, tune=T, lex=LEX,
    )
rows = talk_rows()
ok(len(rows) == 1 and rows[0]["source"] == "checkin", "baseline off-normal triggers exactly one waiting checkin")
ok("well off normal" in rows[0]["why"].lower() and "not a confirmed pattern" in rows[0]["why"].lower(),
   "off-normal why cites zone and trigger: %r" % rows[0]["why"])
ok(len(rows[0]["topic"]) <= 120 and len(rows[0]["why"]) <= 200 and "\n" not in rows[0]["why"],
   "off-normal topic and why meet length and single-line limits")
con.close()

# ── 8. Never empty or generic text guard ──
print("8. empty or generic text refused")
reset_talk_queue()
at = ts(2026, 12, 15, 17, 0)
ok(rd._enqueue_checkin("", "day_off", "valence", "down", ["little_data"], {}, at, "day_off:valence:down") is False,
   "empty question refused")
ok(rd._enqueue_checkin("   ", "day_off", "valence", "down", ["little_data"], {}, at, "day_off:valence:down") is False,
   "whitespace question refused")
ok(rd._enqueue_checkin("Valid question?", "day_off", "valence", "down", [], {}, at, "day_off:valence:down") is False,
   "missing triggers and off-normal reason refused (no generic why)")
ok(talk_rows() == [] and not os.path.exists(routines.db_path()),
   "refused inputs never touch talk_queue")

# ── 9. Told, then brushed off: the same question stays away for 7 days, with a restart between every step ──
print("9. told then brushed off = that question is quiet for 7 days (a new process for every step)")
import json  # noqa: E402
import subprocess  # noqa: E402
import sys  # noqa: E402

import rivia_emotion as emotion  # noqa: E402

HEAVY = "ugh annoying ugh"
PROC = """
import json, os, sys
import _paths
_paths.add_code_to_path()
from pathlib import Path
import baseline
import rivia_normal as normal
import rivia_reading as rd
import rivia_speak as speak
rd.CALENDAR = lambda a, b: []
LEX = baseline.Lexicon(Path(%r))
T = rd.code_tune()
step, at, mid, text = json.loads(sys.argv[1])
con = normal.db_open()
if step == "say":
    rd.take({"message_id": mid, "text": text, "sent_at": at * 1000}, con=con, now=at, tune=T, lex=LEX)
elif step == "tell":
    speak.read_waiting(now=at)
rows = rd.log_rows(con, 0)
print(json.dumps({k: [r for r in rows if r["kind"] == k] for k in ("would_ask", "skip_ask", "answer")}))
""" % str(LEXF)


def step(name, at, mid=None, text=None):
    r = subprocess.run([sys.executable, "-c", PROC, json.dumps([name, at, mid, text])], capture_output=True, text=True,
                       cwd=os.path.dirname(os.path.abspath(__file__)), env=dict(os.environ), timeout=120)
    assert r.returncode == 0, r.stderr[-2000:]
    return json.loads(r.stdout.strip().splitlines()[-1])


def fresh_disk():
    """No talk queue, no body.db: the start of a new made-up life."""
    reset_talk_queue()
    import rivia_store as store
    for ext in ("", "-wal", "-shm"):
        if os.path.exists(store.db_path("body") + ext):
            os.remove(store.db_path("body") + ext)


fresh_disk()
mood_before = emotion.read_all()
d0 = ts(2026, 12, 14, 12, 0)
log = step("say", d0, "r1", HEAVY)
TOPIC = log["would_ask"][0]["topic"]
ok(len(log["would_ask"]) == 1 and talk_rows()[0]["source_id"] == "%s:%d" % (TOPIC, int(d0)),
   "her question waits in the talk queue under its own topic and time")
step("tell", d0 + 60)
ok(talk_rows()[0]["status"] == "told", "she really asked it")
log = step("say", d0 + 120, "r2", "nah, drop it")
ok([a["answer"] for a in log["answer"]] == ["brushed_off"] and log["answer"][0]["topic"] == TOPIC,
   "his next message is read as the answer: a brush-off, for that question")
for day in (1, 3, 6):
    log = step("say", d0 + day * 86400, "r-day%d" % day, HEAVY)
ok(len(log["would_ask"]) == 1 and len(log["skip_ask"]) == 3 and all("brushed" in s["why"] for s in log["skip_ask"])
   and len(talk_rows()) == 1, "the same question stays away for 7 days, across restarts")
log = step("say", d0 + 8 * 86400, "r-day8", HEAVY)
ok(len(log["would_ask"]) == 2 and len([r for r in talk_rows() if r["status"] == "waiting"]) == 1,
   "after 7 days it may come up again")
ok(emotion.read_all() == mood_before, "none of it moved her mood")

# ── 10. Not told = never asked ──
print("10. a question she never got to say has no answer")
for what in ("waiting", "ignored", "dropped"):
    reset_talk_queue()
    con = fresh_body_db()
    at = ts(2026, 12, 14, 12, 0)
    rd.take({"message_id": "n1", "text": HEAVY, "sent_at": at * 1000}, con=con, now=at, tune=T, lex=LEX)
    qid = talk_rows()[0]["id"]
    if what == "ignored":
        speak.acknowledge("ignored", [qid], now=at + 30)
    elif what == "dropped":
        speak.drop_waiting(source="checkin")
    rd.take({"message_id": "n2", "text": "drop it", "sent_at": (at + 60) * 1000}, con=con, now=at + 60, tune=T, lex=LEX)
    ok(not rd.log_rows(con, 0, ("answer",)) and not rd.shelved(con, TOPIC, at + 120, T),
       "%s: \"drop it\" isn't taken for an answer and nothing is kept away" % what)
    con.close()

# ── 11. An agent-job line is never a question ──
print("11. an agent-job line (source 'checkin') is never taken for a question")
reset_talk_queue()
con = fresh_body_db()
at = ts(2026, 12, 14, 12, 0)
JOB = ("The change you asked for is built and tested. It's ready for you to look at.", "A code change finished.",
       "checkin", "agent_job:7:done")
speak.enqueue(*JOB, now=at)
rd.take({"message_id": "j1", "text": HEAVY, "sent_at": at * 1000}, con=con, now=at, tune=T, lex=LEX)
ok([r["source_id"].split(":")[0] for r in talk_rows()] == ["agent_job", "day_off"],
   "a waiting agent-job line isn't an open question, so hers still goes in the queue")
speak.acknowledge("told", [talk_rows()[0]["id"]], now=at + 60)
rd.take({"message_id": "j2", "text": "drop it", "sent_at": (at + 120) * 1000}, con=con, now=at + 120, tune=T, lex=LEX)
ok(not rd.log_rows(con, 0, ("answer",)) and not rd.shelved(con, TOPIC, at + 180, T),
   "only the agent-job line was told: \"drop it\" answers no question of hers")
con.close()
reset_talk_queue()
con = fresh_body_db()
speak.enqueue(*JOB, now=at)
speak.acknowledge("told", [talk_rows()[0]["id"]], now=at + 60)
rd.take({"message_id": "j3", "text": "drop it", "sent_at": (at + 120) * 1000}, con=con, now=at + 120, tune=T, lex=LEX)
ok(not rd.log_rows(con, 0, ("answer",)), "with no question of hers at all, nothing is an answer either")
con.close()

# ── 12. Only his next message, in time, sent after she asked ──
print("12. only his next message, within 3 hours, sent after she asked")


def asked_life(told_after, *says):
    """One question at `at`, told `told_after` seconds later, then his messages [(seconds after told, text)]."""
    reset_talk_queue()
    c = fresh_body_db()
    t0 = ts(2026, 12, 14, 9, 30)
    rd.take({"message_id": "q", "text": HEAVY, "sent_at": t0 * 1000}, con=c, now=t0, tune=T, lex=LEX)
    told = t0 + told_after
    speak.acknowledge("told", [talk_rows()[0]["id"]], now=told)
    for n, (after, text) in enumerate(says):
        rd.take({"message_id": "a%d" % n, "text": text, "sent_at": (told + after) * 1000}, con=c,
                now=max(told, told + after) + 1, tune=T, lex=LEX)
    return c, [r["answer"] for r in rd.log_rows(c, 0, ("answer",))]


c, got = asked_life(60, (90, "what's the plan for work"), (180, "no, leave it"))
ok(got == [], "his next message was about something else: a later \"no, leave it\" isn't the answer")
c, got = asked_life(60, (3 * 3600 + 60, "drop it"))
ok(got == [], "more than 3 hours after she asked: not an answer")
c, got = asked_life(5 * 3600, (60, "drop it"))
ok(got == ["brushed_off"], "a question that waited 5 hours in the queue: the 3 hours start when she asks it")
c, got = asked_life(60, (-30, "drop it"))
ok(got == [], "a message he sent before she asked, arriving late, isn't an answer")
c, got = asked_life(60, (90, "yeah kinda"))
ok(got == ["yes"] and not rd.shelved(c, TOPIC, ts(2026, 12, 14, 12, 0), T), "a yes is kept and shelves nothing")
c, got = asked_life(60, (90, "nope"))
ok(got == ["no"], "a no is kept")

c, got = asked_life(60)
toggles.set_switch("l7.8", False, door="app_button")
off = {"message_id": "off-a", "text": "drop it", "sent_at": (ts(2026, 12, 14, 9, 31) + 100) * 1000}
rd.take(dict(off), con=c, now=ts(2026, 12, 14, 9, 34), tune=T, lex=LEX)
ok(got == [] and rd.log_rows(c, 0, ("answer",)) == [], "7.8 switched off after she asked: his answer isn't read")
toggles.set_switch("l7.8", True, door="app_button")
rd.take(dict(off, text="drop it, ok"), con=c, now=ts(2026, 12, 14, 9, 35), tune=T, lex=LEX)
ok([r["answer"] for r in rd.log_rows(c, 0, ("answer",))] == ["brushed_off"], "back on: the same message is read")

# ── 13. An answer changes nothing else ──
print("13. an answer changes nothing else, and an edited answer replaces the old one")
at = ts(2026, 12, 14, 9, 31)
before = (emotion.read_all(), c.execute("select * from reading_patterns").fetchall())
c, got = asked_life(60, (90, "whatever, drop it"))
ok((emotion.read_all(), c.execute("select * from reading_patterns").fetchall()) == before,
   "her mood and his patterns are exactly as before")
again = {"message_id": "a0", "text": "whatever, drop it", "sent_at": (at + 90) * 1000}
rd.take(dict(again), con=c, now=at + 200, tune=T, lex=LEX)
ok(len(rd.log_rows(c, 0, ("answer",))) == 1, "a resend of the same message adds no second answer")
rd.take(dict(again, text="yes, you're right"), con=c, now=at + 260, tune=T, lex=LEX)
ok([r["answer"] for r in rd.log_rows(c, 0, ("answer",))] == ["yes"] and not rd.shelved(c, TOPIC, at + 300, T),
   "he edits his answer: the new words replace the old brush-off")
rd.take(dict(again, text="what's the plan for work"), con=c, now=at + 320, tune=T, lex=LEX)
ok(rd.log_rows(c, 0, ("answer",)) == [], "edited into something else: no answer is left")

# ── 14. The view tells the truth; the daily limit counts a question held over from yesterday ──
print("14. the view says which questions she really asked")
reset_talk_queue()
con = fresh_body_db()
d1 = ts(2026, 12, 14, 12, 0)
rd.take({"message_id": "v1", "text": HEAVY, "sent_at": d1 * 1000}, con=con, now=d1, tune=T, lex=LEX)
con.execute("update reading_log set row = json_set(row, '$.sent', json('false'), '$.note', "
            "'shadow: logged only, she didn''t ask') where kind = 'would_ask'")   # as rows from before this change read
v = rd.view(con=con, now=d1 + 10, tune=T)["would_ask"]
ok(len(v) == 1 and v[0]["sent"] is False and v[0]["state"] == "waiting" and "waiting" in v[0]["triggers"],
   "still in the queue: not asked yet")
d2 = d1 + 86400 - 3 * 3600
speak.read_waiting(now=d2)
rd.take({"message_id": "v2", "text": "plan work", "sent_at": (d2 + 60) * 1000}, con=con, now=d2 + 60, tune=T, lex=LEX)
v = rd.view(con=con, now=d2 + 120, tune=T)["would_ask"]
ok(v[0]["sent"] is True and v[0]["asked_at"] == d2 and v[0]["state"] == "asked" and "asked" in v[0]["triggers"],
   "told: the view says she asked it, and when")
ok(not any("shadow" in json.dumps(r).lower() or "didn't ask" in json.dumps(r) for r in v),
   "the old \"she didn't ask\" note is gone, also from rows written before")
for k in range(3):
    t = d2 + 3600 * (k + 1)
    rd.take({"message_id": "v3%d" % k, "text": HEAVY, "sent_at": t * 1000}, con=con, now=t, tune=T, lex=LEX)
    speak.read_waiting(now=t + 5)
told_today = [r for r in talk_rows() if r["status"] == "told" and rd._day(r["told_at"]) == rd._day(d2)]
ok(len(told_today) == T["asks_per_day"] == 2,
   "yesterday's held question counts today: she asks at most 2 a day, whatever day they came up")
v = rd.view(con=con, now=d2 + 4 * 3600, tune=T)["would_ask"]
ok([r["state"] for r in v] == ["asked", "asked"], "both show as asked: %s" % [r["state"] for r in v])
reset_talk_queue()
v = rd.view(con=con, now=d2 + 4 * 3600, tune=T)["would_ask"]
ok(all(r["sent"] is False and r["state"] == "not_asked" for r in v), "no talk item for it: not asked")
con.close()

# ── 15. One message gives at most one question, and it counts once ──
# From here on also through the phone's own routes and her own tool door; every sit() is a new server on the same folder.
print("15. one unclear message is one question, before and after the quick read")
from _life import Life  # noqa: E402


def checkin_life():
    life = Life(False, tone={"ugh": -3})
    Path(life.dir, "none").write_text(LEXF.read_text(encoding="utf-8"), encoding="utf-8")   # where a Life looks for the word list
    return life


UNCLEAR = ["turn", "A", HEAVY, {"read": True}]     # he sends it, and both her reads of it are over
QUEUE = ["tool", "my_talk_queue"]                  # she reads what waits, and tells him


def told_topics(answer):
    return [r["topic"] for r in answer["result"]]


reset_talk_queue()
con = fresh_body_db()
at = ts(2026, 12, 14, 12, 0)
one = {"message_id": "o1", "text": HEAVY, "sent_at": at * 1000}
rd.take(dict(one), con=con, now=at, tune=T, lex=LEX)
speak.read_waiting(now=at + 1)
rd.store_flash(con, "o1", {"v": -0.9, "a": 0.2, "d": -0.2}, "ok", now=at + 3, tune=T)
ok(len(rd.log_rows(con, 0, ("would_ask",))) == 1 and rd.asks_today(con, at + 3) == 1 and len(talk_rows()) == 1,
   "she asked before the quick read came back: that read doesn't ask again, and the question counts once")
rd.take(dict(one, text="ugh annoying wrong ugh"), con=con, now=at + 60, tune=T, lex=LEX)
ok(rd.asks_today(con, at + 60) == 1 and len(talk_rows()) == 1, "nor does an edit of the same message")
con.close()

life = checkin_life()
first, said = life.sit(UNCLEAR, QUEUE, clock="2026-12-14 12:00")
ok(first["talk"]["waiting"] == 1 and len(told_topics(said)) == 1, "an unclear message: one question, and she asks it")
second, said = life.sit(UNCLEAR, QUEUE, clock="2026-12-14 14:00")
ok(second["talk"]["waiting"] == 1 and len(told_topics(said)) == 1, "after a restart the day's second question is still there for another one")
third, card = life.sit(UNCLEAR, ["page", "reading"], clock="2026-12-14 16:00")
ok(third["talk"]["waiting"] == 0 and "used up" in card["skipped_asks"][-1]["why"], "a third stays unasked: two a day is still the limit")

# ── 16. After a yes or a no the same question is quiet for the rest of that day ──
print("16. answered yes or no: not the same question again that day")
for answer in ("yeah kinda", "nope"):
    life = checkin_life()
    _, said, after = life.sit(UNCLEAR, QUEUE, ["turn", "A", answer, {"read": True}], clock="2026-12-14 10:00")
    ok(len(told_topics(said)) == 1 and after["talk"]["waiting"] == 0, "%r: she asks, and his answer brings no new question" % answer)
    again, card = life.sit(UNCLEAR, ["page", "reading"], clock="2026-12-14 15:00")
    ok(again["talk"]["waiting"] == 0 and card["skipped_asks"][-1]["why"] == "you answered this today",
       "%r: after a restart the same question stays away, and the card says why" % answer)
    next_day, back = life.sit(UNCLEAR, QUEUE, clock="2026-12-15 10:00")
    ok(next_day["talk"]["waiting"] == 1 and told_topics(back) == told_topics(said), "%r: the next day it may come up again" % answer)

reset_talk_queue()
con = fresh_body_db()
at = ts(2026, 12, 14, 9, 30)
with patch.object(rd, "CALENDAR", side_effect=OSError("calendar down")):
    rd.take({"message_id": "c1", "text": HEAVY, "sent_at": at * 1000}, con=con, now=at, tune=T, lex=LEX)
    speak.read_waiting(now=at + 60)
    # sent before she asked, read after it (a spoken message arrives late)
    rd.take({"message_id": "c2", "text": "ugh annoying", "sent_at": (at + 50) * 1000}, con=con, now=at + 70, tune=T, lex=LEX)
    rd.take({"message_id": "c3", "text": "yes", "sent_at": (at + 90) * 1000}, con=con, now=at + 90, tune=T, lex=LEX)
ok([r["answer"] for r in rd.log_rows(con, 0, ("answer",))] == ["yes"] and [r["status"] for r in talk_rows()] == ["told"],
   "a message from just before she asked doesn't queue the same question again behind his answer")
at = ts(2026, 12, 14, 15, 0)
rd.take({"message_id": "c4", "text": HEAVY, "sent_at": at * 1000}, con=con, now=at, tune=T, lex=LEX)
topics = {r["topic"] for r in rd.log_rows(con, 0, ("would_ask", "skip_ask"))}
ok(topics == {"other:valence:down", "day_off:valence:down"} and not [r for r in talk_rows() if r["status"] == "waiting"],
   "the calendar is back, so it's a day off now: her words would be the same, so it's the same question")
con.execute("update reading_log set topic = null")        # what deleting that day in History leaves behind
rd.take({"message_id": "c5", "text": HEAVY, "sent_at": (at + 60) * 1000}, con=con, now=at + 60, tune=T, lex=LEX)
ok(rd.message(con, "c5") is not None, "a day deleted in History doesn't stop her reading")
con.close()

# ── 17. Switched off, a waiting question is gone for good; an agent-job line with the same source stays ──
print("17. 7.8 or Layer 7 switched off drops the question that waits, and only that")
JOB_LINE, state = JOB[0], lambda card: card["would_ask"][-1]["state"]  # noqa: E731
for switch in ("l7.8", "l7"):
    off, on = ["switch", switch, False], ["switch", switch, True]
    # he switches it off: nothing in her count, and only the job's line when she reads the queue after a restart
    life = checkin_life()
    before, _, _, counted = life.sit(UNCLEAR, ["queue", *JOB], off, ["turn", "A", "plan work"], clock="2026-12-14 12:00")
    ok(before["talk"]["waiting"] == 1 and counted["talk"]["waiting"] == 1, "%s off: her question isn't counted, the job's line is" % switch)
    said, card, _, later, again = life.sit(QUEUE, ["page", "reading"], on, ["turn", "A", "plan work"], QUEUE, clock="2026-12-14 12:30")
    ok(told_topics(said) == [JOB_LINE] and state(card) == "not_asked", "%s off, after a restart: she tells the job's line only" % switch)
    ok(later["talk"]["waiting"] == 0 and told_topics(again) == [], "%s on again: the old question doesn't come back" % switch)
    # off and on again before anything looked at the queue
    life = checkin_life()
    life.sit(UNCLEAR, ["queue", *JOB], off, on, clock="2026-12-14 12:00")
    card, turn, new, said = life.sit(["page", "reading"], ["turn", "A", "plan work"], UNCLEAR, QUEUE, clock="2026-12-14 12:30")
    ok(turn["talk"]["waiting"] == 1 and state(card) == "not_asked", "%s off and on in one go: gone all the same" % switch)
    ok(new["talk"]["waiting"] == 2 and told_topics(said)[0] == JOB_LINE and len(told_topics(said)) == 2,
       "%s: and it doesn't stand in the way of a new one" % switch)

reset_talk_queue()
con = fresh_body_db()
at = ts(2026, 12, 14, 12, 0)
rd.take({"message_id": "h1", "text": HEAVY, "sent_at": at * 1000}, con=con, now=at, tune=T, lex=LEX)
speak.acknowledge("ignored", [talk_rows()[0]["id"]], now=at + 5)
ok(speak._summary(at + 6) == (0, 1), "he ignored it: held until he asks")
toggles.set_switch("l7.8", False, door="app_button", now=at + 10)
ok(speak._summary(at + 11) == (0, 0), "switched off: a held one goes too")
with open(toggles.log_path(), "a") as f:
    f.write('{"at": 17\nnot json\n')
toggles.set_switch("l7.8", True, door="app_button", now=at + 20)
ok(speak._summary(at + 21) == (0, 0), "also with a damaged line in the switches' log")
con.close()
reset_talk_queue()

print("\n%d checks passed" % COUNT["n"])
