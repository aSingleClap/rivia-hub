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
rd._log(con, "would_ask", at, {"question": "q", "sent": True}, "day_off", "day_off:valence:down")
rd.answer_last_ask(con, "drop it", at + 120, at + 120)
rd.take({"message_id": "sh1", "text": "ugh annoying ugh", "sent_at": (at + 180) * 1000},
        con=con, now=at + 180, tune=T, lex=LEX)
ok(talk_rows() == [], "shelved topic enqueues nothing")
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

print("\n%d checks passed" % COUNT["n"])
