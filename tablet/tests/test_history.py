"""History auto-delete, and deleting a day or a chat (wishlist wave 3, T162), on throwaway data only.

Everything runs on a throwaway RIVIA_DIR set for the whole run before any rivia module is imported. Nothing here
touches the live ~/rivia, ~/.rivia or ~/storage/shared/rivia, and nothing copies today.db.
  1. What must never be touched comes first: memories, questions, mood and baseline files, rules, settings, triggers,
     notebooks, projects, health, notifications lines, trust, backup state: byte or row exact before and after.
  2. Off by default, 3, 18 or 36 months only; a wrong door (not the app button) changes nothing.
  3. Preview first (counts only, no text), then a confirm token good for 5 minutes and for exactly that preview.
  4. Exact row sets after for every store: a day, a chat that spans midnight, DST day edges in New York time.
  5. A stale token, a changed row set, an expired or reused token; a crash between stores; empty and missing databases.
  6. The nightly run: once a night, after the dream, batches, a store that fails is retried and reported.
  7. Static: no mood or baseline code, no model tool, no paywall words.
    python test_history.py
"""
import hashlib
import json
import os
import sqlite3
import sys
import tempfile
from datetime import datetime

TMP = tempfile.mkdtemp(prefix="rivia-history-")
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
    RIVIA_JWT_KEY="history-test-only-signing-key",
    RIVIA_TRUST_KILL="0",
    RIVIA_DREAM="0",
)
for _k in ("RIVIA_CONNECTORS_DIR", "RIVIA_APPS_DIR", "GEMINI_API_KEY", "RIVIA_MEMORY_LOG"):
    os.environ.pop(_k, None)

import _paths  # noqa: E402
_paths.add_code_to_path()

import rivia_agent_jobs as agent_jobs  # noqa: E402
import rivia_followups as followups  # noqa: E402
import rivia_checkin_proof as proof  # noqa: E402
import rivia_history as history  # noqa: E402
import rivia_history_app as app  # noqa: E402
import rivia_import as rimport  # noqa: E402
import rivia_jobs as jobs  # noqa: E402
import rivia_memory as memory  # noqa: E402
import rivia_appraisal as appraisal  # noqa: E402
import rivia_expression as expression  # noqa: E402
import rivia_normal as normal  # noqa: E402
import rivia_reading as reading  # noqa: E402
import rivia_satisfaction as satisfaction  # noqa: E402
import rivia_style as style  # noqa: E402
import rivia_research as research  # noqa: E402
import rivia_routines as routines  # noqa: E402
import rivia_speak as speak  # noqa: E402
import rivia_store as store  # noqa: E402
import rivia_time as rtime  # noqa: E402

FAILED = 0
FAIL_LABELS = []
CHECKS = 0


def ok(cond, label):
    global FAILED, CHECKS
    CHECKS += 1
    if cond:
        print("  ok ·", label)
    else:
        print("FAIL ·", label)
        FAILED += 1
        FAIL_LABELS.append(label)


def at(y, m, d, hh=12, mm=0, fold=0):
    return datetime(y, m, d, hh, mm, fold=fold, tzinfo=rtime.TZ).timestamp()


NOW = at(2026, 12, 22, 12)
D = "2026-12-10"            # the day most tests delete
D_PREV, D_NEXT = "2026-12-09", "2026-12-11"
TODAY = "2026-12-22"
DAY_S = 86400


def path(name):
    return os.path.join(RIVIA, name)


def connect(name):
    return sqlite3.connect(path(name), isolation_level=None)


def dump(dbname, tables=None):
    """{table: sorted rows} for one throwaway database, or {} when the file is missing. Virtual-table internals skipped."""
    if not os.path.exists(path(dbname)):
        return {}
    con = connect(dbname)
    try:
        names = [r[0] for r in con.execute("select name from sqlite_master where type='table' and name not like "
                                           "'%\\_fts%' escape '\\' and name not like 'sqlite_%' order by name")]
        out = {}
        for n in names:
            if tables is not None and n not in tables:
                continue
            out[n] = sorted(repr(r) for r in con.execute("select * from %s" % n))
        return out
    finally:
        con.close()


def sha(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        h.update(f.read())
    return h.hexdigest()


def tree():
    """Every file under RIVIA: relative path -> sha256 (so a stray copy or a change shows)."""
    out = {}
    for root, _dirs, files in os.walk(RIVIA):
        for f in files:
            p = os.path.join(root, f)
            out[os.path.relpath(p, RIVIA)] = sha(p)
    return out


# ---------------------------------------------------------------- fixture


def wipe():
    for root, dirs, files in os.walk(RIVIA, topdown=False):
        for f in files:
            os.remove(os.path.join(root, f))
        for d in dirs:
            os.rmdir(os.path.join(root, d))
    history._TOKENS.clear()
    history._TEST_HOOK = None
    history.BATCH = 500


def jpeg(day, name, data=b"\xff\xd8\xff\xe0test"):
    folder = os.path.join(RIVIA, "images", day)
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, name + ".jpg"), "wb") as f:
        f.write(data + name.encode())
    return "%s/%s.jpg" % (day, name)


SEEDED = {}


def seed():
    """Day-log rows, archive copies, photos and every other store, with rows that are history and rows that are not."""
    wipe()
    S = SEEDED
    S.clear()
    con = memory.today_open()
    try:
        def ev(kind, text, when, mid=None, chat=None, meta=None):
            return memory.add_event(con, kind, text, at=when, message_id=mid, chat_id=chat, meta=meta, now=when)

        S["m1"] = ev("message", "hello from day D", at(2026, 12, 10, 10), "m1", "chatA")
        S["r1"] = ev("reply", "her reply on D", at(2026, 12, 10, 10, 1), "r1", "chatA")
        S["l1"] = ev("line", "mood: calm", at(2026, 12, 10, 10, 1), "line:m1")
        S["m2"] = ev("message", "chat B on D", at(2026, 12, 10, 14), "m2", "chatB")
        S["r2"] = ev("reply", "her reply to B", at(2026, 12, 10, 14, 1), "r2", "chatB")
        S["l2"] = ev("line", "mood: calm", at(2026, 12, 10, 14, 1), "line:m2")
        S["t1"] = ev("tool", "a tool she used", at(2026, 12, 10, 16), meta={"connector": "x", "tool": "y"})
        rel_a = jpeg(D, "photoA")
        rel_b = jpeg(D, "photoB")
        S["i1"] = ev("image", memory.IMAGE_TEXT, at(2026, 12, 10, 11), "image:photoA", "chatA", {"file": rel_a})
        S["i2"] = ev("image", memory.IMAGE_TEXT, at(2026, 12, 10, 15), "image:photoB", "chatB", {"file": rel_b})
        # chat A runs past midnight into the next day
        S["m3"] = ev("message", "still chat A after midnight", at(2026, 12, 11, 0, 10), "m3", "chatA")
        S["r3"] = ev("reply", "her reply after midnight", at(2026, 12, 11, 0, 11), "r3", "chatA")
        S["l3"] = ev("line", "mood: calm", at(2026, 12, 11, 0, 11), "line:m3")
        rel_c = jpeg(D_NEXT, "photoC")
        S["i3"] = ev("image", memory.IMAGE_TEXT, at(2026, 12, 11, 0, 12), "image:photoC", "chatA", {"file": rel_c})
        # other days and chats, never part of a day-D or chat-A delete
        S["m4"] = ev("message", "chat C the day before", at(2026, 12, 9, 9), "m4", "chatC")
        S["m5"] = ev("message", "chat D the day after", at(2026, 12, 11, 9), "m5", "chatD")
        S["m6"] = ev("message", "today unsorted", at(2026, 12, 22, 9), "m6", "chatE")
        rel_o = jpeg("2026-12-09", "photoOld")
        S["i4"] = ev("image", memory.IMAGE_TEXT, at(2026, 12, 9, 9, 5), "image:photoOld", "chatC", {"file": rel_o})
        # old rows for the nightly cut (older than 3 months from 2026-12-22)
        S["old1"] = ev("message", "very old", at(2026, 8, 1, 9), "old1", "chatOld")
        S["old2"] = ev("message", "just inside 3 months", at(2026, 9, 25, 9), "old2", "chatOld2")
    finally:
        con.close()
    S["rel"] = dict(a=rel_a, b=rel_b, c=rel_c, o=rel_o)
    jpeg("2026-05-01", "photoAncient")
    # a sealed copy of the day log (dream_archive), kept 3 nights
    arc_dir = os.path.join(RIVIA, "dream_archive")
    os.makedirs(arc_dir)
    arc = sqlite3.connect(os.path.join(arc_dir, "2026-12-12.db"), isolation_level=None)
    arc.executescript(memory.TODAY_SCHEMA)
    for i, (day, kind, chat, mid, meta) in enumerate([
            (D, "message", "chatA", "am1", "{}"), (D, "message", "chatB", "am2", "{}"),
            (D_PREV, "message", "chatC", "am3", "{}"), (D_NEXT, "reply", "chatA", "am4", "{}"),
            (D, "line", None, "line:am1", "{}")], start=500):
        arc.execute("insert into events(id, at, day, kind, chat_id, message_id, text, text_hash, head_hash, meta, "
                    "logged_at) values (?,?,?,?,?,?,?,?,?,?,?)",
                    (i, at(int(day[:4]), int(day[5:7]), int(day[8:]), 8), day, kind, chat, mid, "copy " + mid,
                     "h" + mid, None, meta, 1.0))
    arc.close()
    old = sqlite3.connect(os.path.join(arc_dir, "2026-08-02.db"), isolation_level=None)
    old.executescript(memory.TODAY_SCHEMA)
    old.execute("insert into events(id, at, day, kind, chat_id, message_id, text, text_hash, meta, logged_at) values "
                "(900, ?, '2026-08-01', 'message', 'chatOld', 'aold', 'archived old', 'h', '{}', 1.0)",
                (at(2026, 8, 1, 9),))
    old.close()
    # memory.db: long-term memories (never deleted), questions, dream reports, change log, imports
    mc = memory.memory_open()
    try:
        def mem(text, day, ids, status="active"):
            mc.execute("insert into memories(kind, text, about, confidence, source, status, created_at, updated_at) "
                       "values ('fact', ?, 'x', 0.7, ?, ?, 1.0, 1.0)",
                       (text, json.dumps([{"day": day, "event_ids": ids}]), status))
        mem("memory from D", D, [S["m1"]])
        mem("memory from D and chat A", D_NEXT, [S["m3"]])
        mem("memory from the day before", D_PREV, [S["m4"]])
        mem("memory from D already replaced", D, [S["m2"]], "replaced")
        mc.execute("insert into questions(text, why, status, created_at, expires_at, closed_at) values "
                   "('open q', 'w', 'open', 1.0, 2.0, null), ('old answered q', 'w', 'answered', 1.0, 2.0, 3.0)")
        for night, when in (("2026-12-11", at(2026, 12, 11, 3, 30)), ("2026-12-10", at(2026, 12, 10, 3, 30)),
                            ("2026-08-02", at(2026, 8, 2, 3, 30)), ("2026-12-12", at(2026, 12, 12, 3, 30))):
            mc.execute("insert into dream_reports(night, mode, status, lines, counts, started_at, finished_at) values "
                       "(?, 'live', 'ok', '[\"line\"]', '{}', ?, ?)", (night, when, when))
        for when in (at(2026, 12, 10, 3, 31), at(2026, 12, 10, 23, 59), at(2026, 12, 11, 0, 1), at(2026, 8, 2, 4, 0)):
            mc.execute("insert into changes(at, door, memory_id, action, note) values (?, 'dream', 1, 'add', 'n')",
                       (when,))
        mc.executescript(rimport.IMPORT_SCHEMA)
        mc.execute("insert into imports(id, source, status, parts, created_at, updated_at) values "
                   "('imp-done', 'x', 'done', 1, ?, ?), ('imp-open', 'x', 'open', 2, ?, ?)",
                   (at(2026, 12, 10, 9), at(2026, 12, 10, 9), at(2026, 12, 10, 9), at(2026, 12, 10, 9)))
        for iid, state, when, text in (("imp-done", "accepted", at(2026, 12, 10, 9), "item accepted on D"),
                                       ("imp-done", "rejected", at(2026, 12, 10, 9, 5), "item rejected on D"),
                                       ("imp-done", "accepted", at(2026, 12, 9, 9), "item accepted day before"),
                                       ("imp-open", "pending", at(2026, 12, 10, 9), "item still pending on D"),
                                       ("imp-done", "accepted", at(2026, 8, 1, 9), "item accepted long ago")):
            mc.execute("insert into import_items(import_id, text, kind, state, created_at, decided_at) values "
                       "(?, ?, 'fact', ?, ?, ?)", (iid, text, state, when, when if state != "pending" else None))
        mc.execute("insert into memory_vectors values (1, 'h', 'm', x'00')")
    finally:
        mc.close()
    # routines.db: notes, runs, goals, hand-offs, talk items, follow-ups, agent jobs
    rc = routines._open_rw()
    try:
        rc.executescript(speak.SCHEMA + ";" + followups.SCHEMA + ";" + agent_jobs.SCHEMA)
        for text, status, when in (("note seen D", "seen", at(2026, 12, 10, 9)), ("note waiting D", "waiting",
                                    at(2026, 12, 10, 9)), ("note seen day before", "seen", at(2026, 12, 9, 9)),
                                   ("note seen old", "seen", at(2026, 8, 1, 9))):
            rc.execute("insert into notes(at, routine, text, status) values (?, 'r', ?, ?)", (when, text, status))
        for name, due, fin, status in (("r1", "2026-12-10T08:00", at(2026, 12, 10, 8), "ok"),
                                       ("r1", "2026-12-09T08:00", at(2026, 12, 9, 8), "ok"),
                                       ("r2", "2026-08-01T08:00", at(2026, 8, 1, 8), "ok"),
                                       ("r3", "2026-12-21T08:00", at(2026, 12, 21, 8), "ok"),
                                       ("r4", "2026-12-10T09:00", None, "running")):
            rc.execute("insert into runs(name, due_at, started, finished, status) values (?,?,?,?,?)",
                       (name, due, fin, fin, status))
        rc.execute("insert into practice_runs(at, kind, target, log_json) values (?, 'k', 't', '{}')",
                   (at(2026, 12, 10, 9),))
        rc.execute("insert into note_queue(name, results) values ('q', 'r')")

        def job(jid, kind, status, created):
            rc.execute("insert into jobs(id, kind, name, steps_json, limits_json, status, created, by) values "
                       "(?, ?, 'job', '[]', '{}', ?, ?, 'jordan')", (jid, kind, status, created))
        job(1, "goal", "done", at(2026, 12, 10, 9))
        job(2, "goal", "ready", at(2026, 12, 10, 9))             # still open: kept
        job(3, "goal", "stopped", at(2026, 12, 9, 9))
        job(4, "goal", "declined", at(2026, 8, 1, 9))
        job(5, "routine", "ready", at(2026, 12, 10, 9))          # a routine definition: never history
        for rid, jid, when, calls in ((1, 1, at(2026, 12, 10, 9), 1), (2, 2, at(2026, 12, 10, 9, 5), 0),
                                      (3, 3, at(2026, 12, 9, 9), 0), (4, 4, at(2026, 8, 1, 9), 0),
                                      (5, 5, at(2026, 12, 10, 9, 10), 0), (6, 2, at(2026, 12, 22, 8), 1)):
            rc.execute("insert into job_runs(id, job_id, routine, at, step, tool, status, model_calls) values "
                       "(?,?,'r',?,0,'t','ok',?)", (rid, jid, when, calls))
        for jid, created, fin, ann in ((1, at(2026, 12, 10, 9), at(2026, 12, 10, 10), 2),
                                       (3, at(2026, 12, 9, 9), at(2026, 12, 9, 10), 2),
                                       (4, at(2026, 8, 1, 9), at(2026, 8, 1, 10), 2)):
            rc.execute("insert into handoffs(job_id, batch, created, finished, announced) values (?, 'b', ?, ?, ?)",
                       (jid, created, fin, ann))
        for tid, status, when in ((1, "told", at(2026, 12, 10, 9)), (2, "dropped", at(2026, 12, 10, 12)),
                                  (3, "waiting", at(2026, 12, 10, 12)), (4, "told", at(2026, 12, 9, 12)),
                                  (5, "told", at(2026, 8, 1, 12)), (6, "waiting", at(2026, 8, 1, 12))):
            rc.execute("insert into talk_queue(id, created, topic, why, source, source_id, status) values "
                       "(?, ?, 'topic', 'why', 'checkin', 'x', ?)", (tid, when, status))
        for fid, kind, status, created, done in ((1, "topic", "done", at(2026, 12, 9, 9), at(2026, 12, 10, 9)),
                                                 (2, "promise", "active", at(2026, 12, 10, 9), None),
                                                 (3, "topic", "dropped", at(2026, 12, 9, 9), at(2026, 12, 9, 12)),
                                                 (4, "topic", "done", at(2026, 8, 1, 9), at(2026, 8, 1, 10))):
            rc.execute("insert into followups(id, kind, text, author, status, created_at, done_at) values "
                       "(?, ?, 'f', 'jordan', ?, ?, ?)", (fid, kind, status, created, done))
        for day in (D, D_PREV, "2026-08-01", TODAY):
            rc.execute("insert into followup_firings(followup_id, kind, at, day) values (2, 'topic', 1.0, ?)", (day,))
            rc.execute("insert into followup_daily_counts(day, kind, count) values (?, 'topic', 2)", (day,))
        rc.execute("insert into followup_checkins(day, followup_id, created_at) values (?, 4, 1.0), (?, 9, 1.0)",
                   (D, TODAY))
        for aid, status, created, fin in ((1, "done", at(2026, 12, 10, 9), at(2026, 12, 10, 10)),
                                          (2, "running", at(2026, 12, 10, 9), None),
                                          (3, "failed", at(2026, 8, 1, 9), at(2026, 8, 1, 10)),
                                          (4, "waiting_jordan", at(2026, 12, 10, 9), None)):
            rc.execute("insert into agent_jobs(id, created, by, agent, kind, goal, targets_json, capabilities_json, "
                       "status, finished_at) values (?, ?, 'jordan', 'codex', 'code', 'g', '[]', '[]', ?, ?)",
                       (aid, created, status, fin))
        rc.execute("insert into meta(key, value) values ('speak_quiet_start', '22:00'), ('checkin_on', 'True')")
    finally:
        rc.close()
    # research.db
    rs = research._open()
    try:
        for rid, state, created, fin in ((1, "done", at(2026, 12, 10, 9), at(2026, 12, 10, 12)),
                                         (2, "running", at(2026, 12, 10, 9), None),
                                         (3, "unknown_charge", at(2026, 12, 10, 9), at(2026, 12, 10, 12)),
                                         (4, "failed", at(2026, 8, 1, 9), at(2026, 8, 1, 10)),
                                         (5, "cancelled", at(2026, 12, 9, 9), at(2026, 12, 9, 10))):
            rs.execute("insert into research(id, created, question, title, state, finished, report) values "
                       "(?, ?, 'q', 't', ?, ?, 'report text')", (rid, created, state, fin))
            rs.execute("insert into events(research_id, text, created) values (?, 'event text', ?)", (rid, created))
            rs.execute("insert into taps(id, research_id, kind, door, at) values (?, ?, 'k', 'app_button', ?)",
                       ("tap%d" % rid, rid, created))
            rs.execute("insert into ledger(research_id, kind, at, day, month) values (?, 'run', ?, ?, ?)",
                       (rid, created, time_day(created), time_day(created)[:7]))
        rs.execute("insert into meta values ('k', 'v')")
    finally:
        rs.close()
    # body.db: the mood tables (real schemas). Numbers must survive; only wording goes.
    bc = normal.db_open()
    try:
        bc.executescript(reading.SCHEMA + style.SCHEMA + appraisal.SCHEMA + expression.TABLE + satisfaction.SCHEMA)
        def ex(mid, when, outcome="passed", judged=0, asks=0):
            bc.execute("insert into expression_replies(message_id, at, received, words, tool_only, asks, judged, "
                       "asked_result, plain, reworded, outcome, why, changed, ms, mood, style) values "
                       "(?,?,?,12,0,?,?,'answered','her plain reply','her reworded reply',?,'because','what changed',"
                       "310,'calm','warm')", (mid, when, when, asks, judged, outcome))
        ex("r1", at(2026, 12, 10, 10, 1))
        ex("r2", at(2026, 12, 10, 14, 1), asks=1)
        ex("rx", at(2026, 12, 10, 15), outcome="waiting")
        ex("r4", at(2026, 12, 9, 9))
        ex("r9", at(2026, 12, 22, 9))
        ex("rold", at(2026, 8, 1, 9))
        def rm(mid, when, said):
            bc.execute("insert into reading_messages(message_id, at, day, situation, words, terse, correction, lex_v, "
                       "flash_v, flash_status, personal, said, received, text_hash) values (?,?,?,'chat',9,0,0,0.4,0.2,"
                       "'ok',1,?,?,'h')", (mid, when, time_day(when), said, when))
        rm("m1", at(2026, 12, 10, 10), "tired")
        rm("m2", at(2026, 12, 10, 14), None)
        rm("m4", at(2026, 12, 9, 9), "fine")
        rm("old1", at(2026, 8, 1, 9), "fine")
        rm("m6", at(2026, 12, 22, 9), "fine")
        def rl(when, topic, row):
            bc.execute("insert into reading_log(at, day, kind, situation, topic, row) values (?,?,'would_ask','chat',?,?)",
                       (when, time_day(when), topic, json.dumps(row)))
        rl(at(2026, 12, 10, 11), "work", {"question": "How was work?", "zone": "weak", "size": 0.5})
        rl(at(2026, 12, 10, 12), None, {"zone": "weak", "size": 0.25})
        rl(at(2026, 12, 9, 11), "home", {"phrase": "a phrase", "size": 0.75})
        rl(at(2026, 8, 1, 11), "old", {"question": "old q", "size": 1.0})
        def tf(mid, when, text, note):
            bc.execute("insert into trust_feedback(at, day, source, value, area, door, message_id, text, note) values "
                       "(?,?,'words',-1.0,'conversation','app_button',?,?,?)", (int(when), time_day(when), mid, text, note))
        tf("m1", at(2026, 12, 10, 10, 5), "you got that wrong", "he said so")
        tf("m2", at(2026, 12, 10, 14, 5), None, None)
        tf("m4", at(2026, 12, 9, 9, 5), "thanks", None)
        tf("old1", at(2026, 8, 1, 9, 5), "old words", "old note")
        tf("m6", at(2026, 12, 22, 9, 5), "fresh words from today", "fresh note")
        rl(at(2026, 12, 22, 9, 10), "today topic", {"question": "fresh question", "size": 0.5})
        bc.execute("insert into appraisal_state values ('l1', 0.1, 0.2, 0.3, 1.0)")
        bc.execute("insert into appraisal_events(at, day, name, kind, strength, ref, message_id, counted, why) values "
                   "(?, ?, 'thanked', 'x', 2, 'ref1', 'm1', 1, 'a reason')", (at(2026, 12, 10, 10, 2), D))
        bc.execute("insert into style_messages(message_id, at, day, situation, swears, caps, rapid, worked_up, why, "
                   "reaction, received) values ('m1', ?, ?, 'chat', 0, 0, 1, 0, 'why', 'ok', 1.0)", (at(2026, 12, 10, 10), D))
        bc.execute("insert into style_log(at, day, kind, message_id, styled, row) values (?, ?, 'line', 'm1', 1, '{}')",
                   (at(2026, 12, 10, 10), D))
    finally:
        bc.close()
    # stores that are NOT history: files and databases that must stay byte for byte
    for name, body in (("emotion.db", b"mood and baseline bytes"), ("baseline.json", b"{\"v\": 0.1}"),
                       ("toggles.json", b"{\"l9\": true}"), ("notebooks.db", b"notebooks"),
                       ("projects.db", b"projects"), ("health.db", b"health"), ("core.db", b"tools and calls"),
                       ("backup-state.db", b"drive map"), ("trust.db", b"trust evidence"),
                       ("rules.db", b"rules"), ("triggers.db", b"triggers")):
        with open(path(name), "wb") as f:
            f.write(body)
    os.makedirs(path("apps/notifications"))
    with open(path("apps/notifications/lines.db"), "wb") as f:
        f.write(b"notification lines")
    os.makedirs(path("adaptive"))
    with open(path("adaptive/growth.db"), "wb") as f:
        f.write(b"growth")


def time_day(ts):
    return datetime.fromtimestamp(ts, rtime.TZ).date().isoformat()


KEEP_FILES = ["emotion.db", "baseline.json", "toggles.json", "notebooks.db", "projects.db", "health.db", "core.db",
              "backup-state.db", "trust.db", "rules.db", "triggers.db", "apps/notifications/lines.db",
              "adaptive/growth.db"]


def kept_files():
    return {f: sha(path(f)) for f in KEEP_FILES}


def ids(dbname, table, col="id", where="1"):
    if not os.path.exists(path(dbname)):
        return set()
    con = connect(dbname)
    try:
        return {r[0] for r in con.execute("select %s from %s where %s" % (col, table, where))}
    finally:
        con.close()


def event_ids():
    return ids("today.db", "events")


def archive_ids(name):
    p = os.path.join(RIVIA, "dream_archive", name)
    if not os.path.exists(p):
        return set()
    con = sqlite3.connect(p)
    try:
        return {r[0] for r in con.execute("select id from events")}
    finally:
        con.close()


def photos():
    out = set()
    base = os.path.join(RIVIA, "images")
    for root, _d, files in os.walk(base):
        for f in files:
            out.add(os.path.relpath(os.path.join(root, f), base))
    return out


def preview_day(day=D, also_forget=False, now=NOW):
    return history.preview(day=day, also_forget=also_forget, now=now)


def counts_of(pv):
    return {s["id"]: s["count"] for s in pv["stores"]}


# ================================================================ 1. the table of stores
print("\n1. the stores")
ok([s["id"] for s in history.STORES] == [
    "photos", "saved_wording", "day_log", "day_log_copies", "dream_reports", "memory_changes", "talk_items", "notes", "routine_runs",
    "goals", "followups", "agent_jobs", "research", "import_items"], "the stores and their order are the contract's")
ok(all(s.get("label") and s.get("what") for s in history.STORES), "every store has a plain label and a what")
ok(history.ALLOWED_MONTHS == (0, 3, 18, 36), "lengths are off, 3, 18 or 36 months")
ok(history.TOKEN_TTL_S == 300, "a confirm token is good for 5 minutes")

# ================================================================ 2. off by default, settings, doors
print("\n2. off by default, the app door only")
wipe()
ok(history.get_settings()["months"] == 0, "off by default")
ok(not os.path.exists(path("history.db")), "reading the setting creates nothing")
ok(history.tick(NOW) is None, "off: the nightly run does nothing")
for bad in (1, 6, 12, -3, 3.5, True, "3", None):
    try:
        history.set_months(bad)
        ok(False, "length %r is refused" % (bad,))
    except history.HistoryError:
        ok(True, "length %r is refused" % (bad,))
ok(history.get_settings()["months"] == 0, "refused lengths change nothing")
for m in (3, 18, 36, 0):
    history.set_months(m)
    ok(history.get_settings()["months"] == m, "length %d saved" % m)

seed()
before_tree = tree()
for door in ("admin", "agent", "proactive", "routine", "goal", "", None, "app"):
    for body in ({"action": "set_months", "months": 3}, {"action": "preview", "day": D},
                 {"action": "delete", "token": "x"}):
        st, rep = app.handle_post(dict(body), door=door, now=NOW)
        ok(st == 403 and rep.get("code") == "not_allowed", "door %r: %s refused" % (door, body["action"]))
    st, rep = app.handle_get(door=door, now=NOW)
    ok(st == 403, "door %r: the screen is refused" % (door,))
ok(tree() == before_tree and history.get_settings()["months"] == 0, "a wrong door changes nothing at all")

# ================================================================ 3. preview first, counts only
print("\n3. preview")
seed()
before = tree()
files_before = kept_files()
pv = preview_day()
ok(tree() == before, "a preview changes nothing on disk")
ok(pv["ok"] and pv["kind"] == "day" and pv["day"] == D and isinstance(pv["token"], str) and len(pv["token"]) >= 20,
   "preview returns a token and what it is for")
ok(pv["expires_at"] == NOW + 300, "the token ends 5 minutes after the preview")
c = counts_of(pv)
ok(c == {"photos": 2, "day_log": 9, "day_log_copies": 3, "saved_wording": 5, "dream_reports": 1, "memory_changes": 2, "talk_items": 2,
         "notes": 1, "routine_runs": 1, "goals": 3, "followups": 4, "agent_jobs": 1, "research": 3,
         "import_items": 2}, "exact counts for a day: %s" % c)
ok(pv["total"] == sum(c.values()), "the total is the sum")
ok(pv["memories"]["from_it"] == 1 and pv["memories"]["forget"] is False,
   "the preview says how many memories came from that day, and that they stay")
ok("older copies" in pv["backup_note"].lower() or "backups" in pv["backup_note"].lower(),
   "it says plainly that Drive backups made earlier may still hold older copies")
blob = json.dumps(pv)
for secret in ("hello from day D", "her reply on D", "item accepted on D", "memory from D", "report text",
               "event text", "note seen D"):
    ok(secret not in blob, "the preview never carries text: %r" % secret)
ok(tree() == before and kept_files() == files_before, "still unchanged after reading the preview")
pv_forget = preview_day(also_forget=True)
ok(pv_forget["memories"]["forget"] is True and pv_forget["memories"]["from_it"] == 1, "also-forget is shown in the preview")
ok(pv_forget["token"] != pv["token"], "each preview has its own token")
for bad in ("2026-13-01", "2026-02-30", "yesterday", "", None, "2026-12-1", 20261210):
    try:
        history.preview(day=bad, now=NOW)
        ok(False, "day %r is refused" % (bad,))
    except history.HistoryError:
        ok(True, "day %r is refused" % (bad,))
for bad in ("", None, "x" * 81, 5):
    try:
        history.preview(chat_id=bad, now=NOW)
        ok(False, "chat id %r is refused" % (bad,))
    except history.HistoryError:
        ok(True, "chat id %r is refused" % (bad,))
try:
    history.preview(day=D, chat_id="chatA", now=NOW)
    ok(False, "a day and a chat together are refused")
except history.HistoryError:
    ok(True, "a day and a chat together are refused")
try:
    history.preview(now=NOW)
    ok(False, "neither a day nor a chat is refused")
except history.HistoryError:
    ok(True, "neither a day nor a chat is refused")

# ================================================================ 4. delete a day, exact row sets
print("\n4. delete a day")
seed()
S = SEEDED
files_before = kept_files()
mem_before = dump("memory.db", ["memories", "questions", "memory_vectors", "meta"])
pv = preview_day()
st, rep = history.delete(pv["token"], now=NOW + 10)
ok(st == 200 and rep["ok"] is True, "the delete went through")
ok(event_ids() == {S[k] for k in ("m4", "m5", "m6", "i4", "old1", "old2", "m3", "r3", "l3", "i3")},
   "the day log keeps exactly the other days' rows: %s" % sorted(event_ids()))
ok(archive_ids("2026-12-12.db") == {502, 503}, "the sealed copy keeps the other days: %s" % archive_ids("2026-12-12.db"))
ok(archive_ids("2026-08-02.db") == {900}, "an unrelated sealed copy is untouched")
ok(photos() == {S["rel"]["c"], S["rel"]["o"], "2026-05-01/photoAncient.jpg"}, "photos of day D are gone, others stay: %s" % photos())
ok(ids("memory.db", "dream_reports", "night") == {"2026-12-10", "2026-08-02", "2026-12-12"},
   "the dream report that summed up day D is gone (night 2026-12-11): %s" % ids("memory.db", "dream_reports", "night"))
ok(len(ids("memory.db", "changes")) == 2, "change-log rows of day D are gone")
ok(ids("memory.db", "import_items", "text") == {"item accepted day before", "item still pending on D",
                                                "item accepted long ago"}, "reviewed import rows of D are gone; pending stays")
ok(ids("memory.db", "imports", "id") == {"imp-open", "imp-done"}, "imports that still have items stay")
ok(ids("routines.db", "talk_queue") == {3, 4, 5, 6}, "told and dropped talk items of D are gone; waiting stays")
ok(ids("routines.db", "notes", "text") == {"note waiting D", "note seen day before", "note seen old"},
   "only the seen note of D is gone")
ok(ids("routines.db", "runs", "due_at") == {"2026-12-09T08:00", "2026-08-01T08:00", "2026-12-21T08:00", "2026-12-10T09:00"},
   "the run mark of D (older than 8 days) is gone; a still-running one stays: %s" % ids("routines.db", "runs", "due_at"))
ok(ids("routines.db", "jobs") == {2, 3, 4, 5}, "the finished goal of D is gone; open goals, routines stay")
ok(ids("routines.db", "job_runs") == {2, 3, 4, 5, 6}, "run rows of the deleted goal go; today's stay (budget)")
ok(ids("routines.db", "handoffs", "job_id") == {3, 4}, "its hand-off goes with it")
ok(ids("routines.db", "followups") == {2, 3, 4}, "the finished follow-up of D is gone; active stays")
ok(ids("routines.db", "followup_firings", "day") == {D_PREV, "2026-08-01", TODAY}, "firings of D gone")
ok(ids("routines.db", "followup_checkins", "day") == {TODAY}, "the check-in mark of D is gone, today's stays")
ok(ids("routines.db", "agent_jobs") == {2, 3, 4}, "the finished agent job of D is gone")
ok(ids("research.db", "research") == {2, 3, 4, 5}, "finished research of D is gone; running and unknown_charge stay")
ok(ids("research.db", "events", "research_id") == {2, 3, 4, 5}, "its events go with it")
ok(ids("research.db", "taps", "research_id") == {2, 3, 4, 5}, "its taps go with it")
ok(len(ids("research.db", "ledger")) == 5, "the spend ledger is never touched")
ok(dump("memory.db", ["memories", "questions", "memory_vectors", "meta"]) == mem_before,
   "long-term memories, questions, vectors and meta are exactly as before")
ok(kept_files() == files_before, "mood, baseline, settings, rules, triggers, notebooks, projects, health, trust, "
   "backup state and notification lines are byte for byte the same")
ok(ids("routines.db", "practice_runs") == {1} and ids("routines.db", "note_queue") == {1} and
   ids("routines.db", "followup_daily_counts", "day") == {D_PREV, "2026-08-01", TODAY},
   "practice runs, queued notes and the daily counters (but D's) stay")
ok(ids("routines.db", "meta", "key") == {"speak_quiet_start", "checkin_on"}, "settings stay")
ok(preview_day()["total"] == 0, "a second preview of that day finds nothing left")

# run marks newer than 8 days are what keeps a routine from running twice: never deleted, even for their own day
seed()
pv = history.preview(day="2026-12-21", now=NOW)
ok(counts_of(pv)["routine_runs"] == 0, "a run mark from the last 8 days is never counted or deleted")

# also forget: memories from the day become 'forgotten', never deleted
seed()
S = SEEDED
pv = preview_day(also_forget=True)
st, rep = history.delete(pv["token"], now=NOW + 10)
mc = connect("memory.db")
rows = {r[0]: r[1] for r in mc.execute("select text, status from memories")}
ok(rows == {"memory from D": "forgotten", "memory from D and chat A": "active", "memory from the day before": "active",
            "memory from D already replaced": "replaced"}, "also-forget marks only that day's active memories: %s" % rows)
ok(mc.execute("select count(*) from memories").fetchone()[0] == 4, "no memory row was ever deleted")
ok(rep["memories"]["forgotten"] == 1, "the reply says how many were forgotten")
mc.close()

# without also-forget the memories are not touched even though their day is gone
seed()
pv = preview_day()
history.delete(pv["token"], now=NOW + 10)
mc = connect("memory.db")
ok({r[0] for r in mc.execute("select status from memories where text = 'memory from D'")} == {"active"},
   "memories made from a deleted day stay active unless asked")
mc.close()

# today's unsorted messages can be deleted too
seed()
S = SEEDED
pv = history.preview(day=TODAY, now=NOW)
ok(counts_of(pv)["day_log"] == 1, "today's unsorted messages can be previewed")
history.delete(pv["token"], now=NOW + 5)
ok(S["m6"] not in event_ids() and S["m5"] in event_ids(), "today's unsorted message is gone, the rest stays")
ok(ids("routines.db", "job_runs") >= {6} and ids("routines.db", "followup_daily_counts", "day") >= {TODAY}
   and ids("routines.db", "followup_checkins", "day") >= {TODAY},
   "deleting today never resets today's budget, daily counters or check-in mark")

# ================================================================ 5. DST day edges in New York time
print("\n5. DST edges")
for day, hours in (("2026-03-08", 23), ("2026-11-01", 25), ("2026-03-07", 24)):
    wipe()
    y, m, d = (int(x) for x in day.split("-"))
    start = at(y, m, d, 0, 0)
    nxt = datetime(y, m, d, tzinfo=rtime.TZ)
    from datetime import timedelta
    next_start = datetime.combine(nxt.date() + timedelta(days=1), datetime.min.time(), tzinfo=rtime.TZ).timestamp()
    ok(round((next_start - start) / 3600) == hours, "%s is %d hours long in New York" % (day, hours))
    rc = routines._open_rw()
    rc.executescript(speak.SCHEMA)
    edges = {"before": start - 1, "first": start, "mid": start + 3600 * 5, "last": next_start - 1, "after": next_start}
    for name, when in edges.items():
        rc.execute("insert into talk_queue(created, topic, why, source, source_id, status) values (?, ?, 'w', 'checkin', "
                   "'x', 'told')", (when, name))
    rc.close()
    con = memory.today_open()
    for name, when in edges.items():
        memory.add_event(con, "message", "text " + name, at=when, message_id=name, chat_id="c-" + name, now=when)
    con.close()
    pv = history.preview(day=day, now=at(2026, 12, 22, 12))
    c = counts_of(pv)
    ok(c["talk_items"] == 3 and c["day_log"] == 3, "%s: first, mid and last instants belong to the day (%s)" % (day, c))
    history.delete(pv["token"], now=at(2026, 12, 22, 12) + 1)
    left = ids("routines.db", "talk_queue", "topic")
    ok(left == {"before", "after"}, "%s: the instants either side stay: %s" % (day, left))
    ok(ids("today.db", "events", "message_id") == {"before", "after"}, "%s: day-log rows either side stay" % day)

# ================================================================ 6. a chat, spanning midnight
print("\n6. delete a chat")
seed()
S = SEEDED
before_all = {k: v for k, v in dump("today.db").items() if k == "events"}
pv = history.preview(chat_id="chatA", now=NOW)
c = counts_of(pv)
ok(pv["kind"] == "chat" and pv["chat_id"] == "chatA", "a chat preview names the chat")
ok(c["day_log"] == 8 and c["day_log_copies"] == 3 and c["photos"] == 2, "a chat's rows, copies and photos are counted: %s" % c)
for sid in ("dream_reports", "memory_changes", "talk_items", "notes", "routine_runs", "goals", "followups",
            "agent_jobs", "research", "import_items"):
    ok(c[sid] == 0, "%s has no chat link: a chat delete never touches it" % sid)
ok(pv["memories"]["from_it"] == 2, "memories made from that chat are counted (both days)")
files_before = kept_files()
other = {k: v for k, v in dump("routines.db").items()}
history.delete(pv["token"], now=NOW + 5)
ok(event_ids() == {S[k] for k in ("m2", "r2", "l2", "t1", "i2", "m4", "m5", "m6", "i4", "old1", "old2")},
   "chat A's rows are gone from both days, with their line rows; others stay: %s" % sorted(event_ids()))
ok(archive_ids("2026-12-12.db") == {501, 502}, "chat A's sealed copies and their lines are gone; others stay: %s" % archive_ids("2026-12-12.db"))
ok(photos() == {S["rel"]["b"], S["rel"]["o"], "2026-05-01/photoAncient.jpg"}, "chat A's photos on both days are gone: %s" % photos())
ok(dump("routines.db") == other, "routines.db is exactly as before")
ok(kept_files() == files_before, "protected files unchanged")
ok(ids("memory.db", "memories", "text") >= {"memory from D", "memory from D and chat A"}, "memories stay")

# ================================================================ 7. tokens
print("\n7. tokens")
seed()
S = SEEDED
pv = preview_day()
t = pv["token"]
st, rep = history.delete(t, now=NOW + 301)
ok(st == 409 and rep["code"] == "token_expired", "a token older than 5 minutes is refused")
ok(S["m1"] in event_ids(), "an expired token deleted nothing")
st, rep = history.delete(t, now=NOW + 1)
ok(st == 409 and rep["code"] == "unknown_token", "an expired token is gone for good")
pv = preview_day()
st, rep = history.delete(pv["token"], now=NOW + 299)
ok(st == 200, "a token still works at 4 minutes 59 seconds")
st, rep = history.delete(pv["token"], now=NOW + 300)
ok(st == 409 and rep["code"] == "unknown_token", "a token works once")
for bad in ("", "nope", None, 5, {"a": 1}, "x" * 500):
    st, rep = history.delete(bad, now=NOW)
    ok(st in (400, 409) and rep["ok"] is False, "token %r is refused" % (bad if not isinstance(bad, str) else bad[:8],))

seed()
S = SEEDED
pv = preview_day()
con = memory.today_open()
memory.add_event(con, "message", "a new message arrived on D", at=at(2026, 12, 10, 20), message_id="late",
                 chat_id="chatNew", now=NOW)
con.close()
snap = tree()
st, rep = history.delete(pv["token"], now=NOW + 60)
ok(st == 409 and rep["code"] == "changed", "if the counts changed since the preview it refuses")
ok(tree() == snap, "and deletes nothing")
ok(rep["preview"]["ok"] and counts_of(rep["preview"])["day_log"] == 10, "and shows a fresh preview")
ok(rep["preview"]["token"] != pv["token"], "with a new token")
st, rep2 = history.delete(pv["token"], now=NOW + 61)
ok(st == 409 and rep2["code"] == "unknown_token", "the old token is spent")
st, rep3 = history.delete(rep["preview"]["token"], now=NOW + 62)
ok(st == 200 and rep3["ok"], "the fresh token works")
ok("late" not in ids("today.db", "events", "message_id"), "and now the new message is included")

# same count, different rows: still refused
seed()
S = SEEDED
pv = preview_day()
con = connect("today.db")
con.execute("delete from events where id = ?", (S["t1"],))
con.close()
con = memory.today_open()
memory.add_event(con, "tool", "a different tool row", at=at(2026, 12, 10, 17), now=NOW,
                 meta={"connector": "x", "tool": "z"})
con.close()
st, rep = history.delete(pv["token"], now=NOW + 5)
ok(st == 409 and rep["code"] == "changed", "the same count with different rows is still a change")

# a token is for exactly one thing: the day or the chat it was shown for, with the same also-forget choice
seed()
S = SEEDED
pv_a = preview_day()
pv_b = history.preview(chat_id="chatB", now=NOW)
history.delete(pv_b["token"], now=NOW + 1)
ok(S["m1"] in event_ids() and S["m2"] not in event_ids(), "the chat token deleted only that chat")
st, rep = history.delete(pv_a["token"], now=NOW + 2)
ok(st == 409 and rep["code"] == "changed", "the day token notices that a chat of that day went, and refuses")
seed()
pv = preview_day(also_forget=False)
st, rep = history.delete(pv["token"], now=NOW + 1)
mc = connect("memory.db")
ok({r[0] for r in mc.execute("select status from memories where text = 'memory from D'")} == {"active"},
   "a preview without also-forget never forgets memories")
mc.close()

# tokens never reach disk or the history database
ok(pv["token"] not in json.dumps(dump("history.db")) if os.path.exists(path("history.db")) else True,
   "tokens are not stored on disk")

# ================================================================ 8. a crash between stores
print("\n8. a crash between stores")
seed()
S = SEEDED
files_before = kept_files()
pv = preview_day()


def boom(store_id):
    if store_id == "goals":
        raise RuntimeError("disk full")


history._TEST_HOOK = boom
before_routines = dump("routines.db", ["jobs", "job_runs", "handoffs"])
st, rep = history.delete(pv["token"], now=NOW + 5)
history._TEST_HOOK = None
ok(st == 200 and rep["ok"] is False and rep["failed"] == ["goals"], "a failing store is reported, the others finished: %s" % rep.get("failed"))
ok(dump("routines.db", ["jobs", "job_runs", "handoffs"]) == before_routines,
   "the failing store is rolled back: none of its tables is half-deleted")
ok(S["m1"] not in event_ids() and ids("routines.db", "talk_queue") == {3, 4, 5, 6}, "stores before and after it were deleted")
ok(rep["stores"]["goals"]["failed"] == "RuntimeError" and "disk full" not in json.dumps(rep), "only the error type is shown")
ok(kept_files() == files_before, "protected files unchanged")
pv2 = preview_day()
ok(counts_of(pv2)["goals"] == 3 and pv2["total"] == 3, "a new preview shows only what is left")
st, rep = history.delete(pv2["token"], now=NOW + 9)
ok(st == 200 and rep["ok"] and ids("routines.db", "jobs") == {2, 3, 4, 5}, "retrying finishes the job")

# a crash inside one store, after some batches, rolls the whole store back
seed()
history.BATCH = 1
calls = []


def boom2(store_id):
    calls.append(store_id)
    if store_id == "day_log":
        raise RuntimeError("late failure")


history._TEST_HOOK = boom2
n_before = len(event_ids())
pv = preview_day()
st, rep = history.delete(pv["token"], now=NOW + 5)
history._TEST_HOOK = None
ok(len(event_ids()) == n_before and "day_log" in rep["failed"], "a store that fails after batches is rolled back whole")
history.BATCH = 500

# ================================================================ 9. empty and missing databases
print("\n9. empty and missing databases")
wipe()
pv = preview_day()
ok(pv["total"] == 0 and all(s["count"] == 0 for s in pv["stores"]), "an empty data folder previews nothing")
ok(os.listdir(RIVIA) == [], "a preview creates no database or folder")
st, rep = history.delete(pv["token"], now=NOW + 1)
ok(st == 200 and rep["ok"] and os.listdir(RIVIA) == [], "deleting nothing creates nothing either")
history.set_months(3)
r = history.prune(NOW)
ok(r["failed"] == [] and sorted(os.listdir(RIVIA)) == ["history.db"], "the nightly run on an empty folder creates only its own settings file")
wipe()
# databases that exist but lack the tables (a fresh install)
sqlite3.connect(path("routines.db")).close()
sqlite3.connect(path("memory.db")).close()
sqlite3.connect(path("today.db")).close()
sqlite3.connect(path("research.db")).close()
pv = preview_day()
ok(pv["total"] == 0, "databases with no tables count as empty")
st, rep = history.delete(pv["token"], now=NOW + 1)
ok(st == 200 and rep["ok"], "and delete cleanly")
wipe()
# a corrupt database fails its store only
with open(path("routines.db"), "wb") as f:
    f.write(b"this is not a database at all, just bytes" * 20)
con = memory.today_open()
memory.add_event(con, "message", "kept row", at=at(2026, 12, 10, 9), message_id="k1", chat_id="c", now=NOW)
con.close()
pv = preview_day()
ok(pv["ok"] and any(s["id"] == "talk_items" and s.get("error") for s in pv["stores"]),
   "a store that can't be read is shown as an error, not hidden")
st, rep = history.delete(pv["token"], now=NOW + 1)
ok(st == 200 and rep["ok"] is False and "talk_items" in rep["failed"] and "k1" not in ids("today.db", "events", "message_id"),
   "the other stores still delete when one is unreadable")

# ================================================================ 10. the nightly run
print("\n10. the nightly run")
seed()
S = SEEDED
history.set_months(3)
files_before = kept_files()
mem_before = dump("memory.db", ["memories", "questions", "memory_vectors", "meta"])
ok(history.tick(at(2026, 12, 22, 2, 0)) is None, "it does not run before the dream is over (05:00 New York)")
ok(history.tick(at(2026, 12, 22, 4, 59)) is None, "not at 04:59 either")
history.BATCH = 2
r = history.tick(at(2026, 12, 22, 5, 0))
history.BATCH = 500
ok(r is not None and r["failed"] == [], "it runs at 05:00: %s" % (r and r["failed"]))
ok(history.tick(at(2026, 12, 22, 6, 0)) is None, "only once a night")
ok(history.get_settings()["last_run"] == "2026-12-22", "the last run is remembered")
ok(history.tick(at(2026, 12, 23, 5, 0)) is not None, "and runs again the next night")
ok(S["old1"] not in event_ids() and S["old2"] in event_ids(), "rows older than 3 months are gone; younger stay")
ok(event_ids() >= {S[k] for k in ("m1", "m2", "m6", "t1")}, "everything newer stays")
ok(archive_ids("2026-08-02.db") == set() and archive_ids("2026-12-12.db") != set(), "an old sealed copy goes, a new one stays")
ok("2026-05-01/photoAncient.jpg" not in photos() and S["rel"]["a"] in photos(), "old photos go, new stay")
ok(ids("memory.db", "dream_reports", "night") == {"2026-12-11", "2026-12-10", "2026-12-12"}, "old dream reports go")
ok(len(ids("memory.db", "changes")) == 3, "old change-log rows go")
ok(ids("routines.db", "talk_queue") == {1, 2, 3, 4, 6}, "old told talk items go; waiting ones stay however old")
ok(ids("routines.db", "jobs") == {1, 2, 3, 5}, "old finished goals go; open ones and routines stay")
ok(ids("routines.db", "agent_jobs") == {1, 2, 4}, "old finished agent jobs go")
ok(ids("research.db", "research") == {1, 2, 3, 5}, "old finished research goes; unknown_charge is never deleted")
ok(ids("memory.db", "import_items", "text") >= {"item accepted day before"} and
   "item accepted long ago" not in ids("memory.db", "import_items", "text"), "old reviewed import rows go")
ok(dump("memory.db", ["memories", "questions", "memory_vectors", "meta"]) == mem_before, "memories and questions exactly as before")
ok(kept_files() == files_before, "protected files unchanged by the nightly run")
ok(history.get_settings()["last_report"]["failed"] == [], "the last run's report is kept (counts only)")
ok("old" not in json.dumps(history.get_settings()["last_report"]).replace("goals", ""), "the report carries no text")

# 18 and 36 months move the cut back
seed()
S = SEEDED
history.set_months(18)
history.tick(at(2026, 12, 22, 5, 0))
ok(S["old1"] in event_ids(), "18 months keeps a 4.7-month-old row")
seed()
history.set_months(36)
history.tick(at(2026, 12, 22, 5, 0))
ok(S["old1"] in ids("today.db", "events"), "36 months keeps it too")
ok(history.cutoff_for(3, at(2026, 12, 31, 5)) == at(2026, 9, 30, 0), "3 months before Dec 31 is Sep 30 (no day past month end)")
ok(history.cutoff_for(36, at(2026, 2, 28, 5)) == at(2023, 2, 28, 0), "36 months is exact in New York time")
ok(history.cutoff_for(18, at(2026, 3, 8, 12)) == at(2024, 9, 8, 0), "18 months back from a DST day is a New York midnight")

# a failing store at night is retried the next night and reported, never half-deleted
seed()
S = SEEDED
history.set_months(3)
history._TEST_HOOK = boom
before_routines = dump("routines.db", ["jobs", "job_runs", "handoffs"])
r = history.tick(at(2026, 12, 22, 5, 0))
history._TEST_HOOK = None
ok(r["failed"] == ["goals"] and dump("routines.db", ["jobs", "job_runs", "handoffs"]) == before_routines,
   "a store that fails at night is reported and left whole")
ok(history.get_settings()["last_run"] != "2026-12-22", "a night with a failure is not marked done")
ok(history.tick(at(2026, 12, 22, 5, 30)) is None, "a failed night is not retried every minute (once an hour)")
ok(history.tick(at(2026, 12, 22, 6, 0)) is not None, "it is retried an hour later")
ok(ids("routines.db", "jobs") == {1, 2, 3, 5}, "and now the old goal is gone")
ok(len(ids("routines.db", "runs")) == 4, "old scheduler run marks go too (older than 8 days)")
ok(history.get_settings()["last_run"] == "2026-12-22", "a clean run is remembered")

# ================================================================ 11. the doors
print("\n11. routes and the app door")
seed()
st, rep = app.handle_get(now=NOW)
ok(st == 200 and rep["months"] == 0 and rep["options"] == [0, 3, 18, 36], "the screen shows the length and the options")
ok("older copies" in rep["backup_note"].lower() or "backups" in rep["backup_note"].lower(), "the screen says Drive backups may hold older copies")
st, rep = app.handle_post({"action": "set_months", "months": 18}, now=NOW)
ok(st == 200 and rep["months"] == 18, "set the length from the app")
st, rep = app.handle_post({"action": "set_months", "months": 7}, now=NOW)
ok(st == 400 and rep["code"] == "bad_request", "an odd length is a 400")
st, rep = app.handle_post({"action": "preview", "day": D, "also_forget": True}, now=NOW)
ok(st == 200 and rep["memories"]["forget"] is True and rep["kind"] == "day", "preview through the door")
tok = rep["token"]
st, rep = app.handle_post({"action": "delete", "token": tok}, now=NOW + 1)
ok(st == 200 and rep["ok"], "delete through the door")
st, rep = app.handle_post({"action": "delete", "token": tok}, now=NOW + 2)
ok(st == 409, "a spent token through the door is a 409")
for body in ({}, {"action": "nope"}, {"action": "preview"}, {"action": "preview", "day": D, "chat_id": "c"},
             {"action": "delete"}, {"action": "set_months"}, {"action": "preview", "day": D, "junk": 1},
             {"action": "delete", "token": "t", "junk": 1}, [], None, "x"):
    st, rep = app.handle_post(body, now=NOW)
    ok(st == 400, "a bad body is a 400: %r" % (body,))
paths = sorted(r.path for r in app.routes())
ok(paths == ["/phone/v1/screens/history", "/phone/v1/settings/history"], "two routes, on the phone path groups: %s" % paths)
ok(app.DOOR == "app_button", "the door is the app button")

# ================================================================ 11b. saved wording: words go, every number stays
print("\n11b. saved wording (the mood tables)")
WORD_COLS = {"expression_replies": {"plain", "reworded", "changed", "why"}, "reading_messages": {"said"},
             "trust_feedback": {"text", "note"}, "reading_log": {"topic", "row"}}


def body_rows():
    """{table: {rowid: {column: value}}} for every table in body.db, as it is."""
    con = connect("body.db")
    con.row_factory = sqlite3.Row
    out = {}
    for (t,) in con.execute("select name from sqlite_master where type = 'table' and name not like 'sqlite_%'").fetchall():
        out[t] = {r["_rid"]: {k: r[k] for k in r.keys() if k != "_rid"} for r in con.execute("select rowid as _rid, * from %s" % t)}
    con.close()
    return out


def numbers_only(rows, drop_ids=()):
    """The rows with every wording column and the deleted rows taken out, so only numbers and labels are compared."""
    out = {}
    for t, rs in rows.items():
        out[t] = {}
        for rid, r in rs.items():
            if (t, rid) in drop_ids:
                continue
            r = {k: v for k, v in r.items() if k not in WORD_COLS.get(t, ())}
            if t == "reading_log":
                r["row"] = {k: v for k, v in json.loads(rows[t][rid]["row"]).items() if k not in ("question", "phrase")}
            out[t][rid] = r
    return out


def exp_id(mid):
    c = connect("body.db")
    r = c.execute("select rowid from expression_replies where message_id = ?", (mid,)).fetchone()
    c.close()
    return r[0] if r else None


for label, run in (("a day", lambda: history.preview(day=D, now=NOW)), ("a chat", lambda: history.preview(chat_id="chatA", now=NOW))):
    seed()
    before = body_rows()
    files_before = kept_files()
    pv = run()
    wc = counts_of(pv)["saved_wording"]
    st, rep = history.delete(pv["token"], now=NOW + 3)
    after = body_rows()
    deleted = {("expression_replies", rid) for rid, r in before["expression_replies"].items()
               if rid not in after["expression_replies"]}
    ok(st == 200 and rep["ok"], "%s: deleted" % label)
    ok(rep["stores"]["saved_wording"]["deleted"] == wc, "%s: the reply counts what the preview counted (%d)" % (label, wc))
    ok(numbers_only(after) == numbers_only(before, deleted), "%s: every number and label in every mood table is exactly as before" % label)
    mids = {r["message_id"] for rid, r in before["expression_replies"].items() if (("expression_replies", rid) in deleted)}
    ok(mids == ({"r1"}), "%s: only the finished expression rows of those messages were deleted: %s" % (label, mids))
    left_words = json.dumps(after["expression_replies"]) + json.dumps(after["reading_messages"]) + json.dumps(after["trust_feedback"])
    for gone_word in ("you got that wrong", "he said so", "tired"):
        ok(gone_word not in left_words, "%s: the words %r are gone from the mood tables" % (label, gone_word))
    ok(after["appraisal_state"] == before["appraisal_state"] and after["appraisal_events"] == before["appraisal_events"]
       and after["style_messages"] == before["style_messages"] and after["style_log"] == before["style_log"],
       "%s: appraisal (her mood state and events) and style rows are byte for byte the same" % label)
    ok(kept_files() == files_before, "%s: protected files unchanged" % label)

seed()
before = body_rows()
history.delete(history.preview(day=D, now=NOW)["token"], now=NOW + 3)
after = body_rows()
rid = [i for i, r in before["expression_replies"].items() if r["message_id"] == "r2"][0]
ok(after["expression_replies"][rid]["plain"] == "" and after["expression_replies"][rid]["reworded"] is None,
   "a reply still waiting for its verdict keeps its row and numbers but loses its wording")
rid = [i for i, r in before["expression_replies"].items() if r["message_id"] == "rx"][0]
ok(after["expression_replies"][rid] == before["expression_replies"][rid], "a reply still waiting to be reworded is untouched")
rid = [i for i, r in before["expression_replies"].items() if r["message_id"] == "r9"][0]
ok(after["expression_replies"][rid] == before["expression_replies"][rid], "wording newer than a day is left (the code still uses it)")
rid = [i for i, r in before["reading_log"].items() if r["topic"] == "work"][0]
ok(json.loads(after["reading_log"][rid]["row"]) == {"zone": "weak", "size": 0.5} and after["reading_log"][rid]["topic"] is None,
   "a reading-log row loses its question and topic, keeps its numbers")
pv = history.preview(day=D, now=NOW)
ok(counts_of(pv)["saved_wording"] == 0, "nothing left to clean for that day")

# the nightly run cleans old wording too, numbers unchanged
seed()
before = body_rows()
history.set_months(3)
history.tick(at(2026, 12, 22, 5, 0))
after = body_rows()
deleted = {("expression_replies", rid) for rid in before["expression_replies"] if rid not in after["expression_replies"]}
ok(len(deleted) == 1 and numbers_only(after) == numbers_only(before, deleted), "nightly: only old wording goes, every number stays")
ok("old words" not in json.dumps(after["trust_feedback"]) and "old q" not in json.dumps(after["reading_log"]),
   "nightly: old wording is gone")

# recent wording: rows younger than a day are remembered (ids only) and cleared at the first night they are a day old
seed()
S = SEEDED
ok(history.get_settings()["months"] == 0, "auto-delete is off for this check")
before = body_rows()
pv = history.preview(day=TODAY, now=NOW)
ok(pv["later"] == "4 recent mood notes will be cleared within two days" and counts_of(pv)["saved_wording"] == 0,
   "the preview says in one line how many recent mood notes will be cleared: %r" % pv["later"])
st, rep = history.delete(pv["token"], now=NOW)
ok(st == 200 and rep["later"] == "4 recent mood notes will be cleared within two days", "the result says so too")
mid = body_rows()
ok(mid == before, "nothing in the mood tables changed yet (they are still in use)")
ok("fresh words" not in json.dumps(history.get_settings()) and "fresh" not in json.dumps(dump("history.db")),
   "only ids are remembered, never words")
pv_again = history.preview(day=TODAY, now=NOW + 60)
st, rep2 = history.delete(pv_again["token"], now=NOW + 60)
ok(st == 200 and rep2["ok"], "deleting the same day again before the night breaks nothing")
ok(len(history._pending()) == 4, "and the same rows are not remembered twice")
r0 = history.tick(at(2026, 12, 23, 5, 0))
ok(r0 is not None and r0["pending_cleared"] == 0, "the first night: the rows are only 20 hours old")
ok("fresh words from today" in json.dumps(body_rows()["trust_feedback"]), "so their words are still there")
r = history.tick(at(2026, 12, 24, 5, 0))
ok(r is not None and r["pending_cleared"] == 4 and r["failed"] == [], "the next night clears them, with auto-delete off: %s" % (r and r.get("pending_cleared")))
after = body_rows()
deleted = {("expression_replies", rid) for rid in before["expression_replies"] if rid not in after["expression_replies"]}
ok(len(deleted) == 1, "the finished reply row of today is gone")
ok(numbers_only(after) == numbers_only(before, deleted), "every number in every mood table is identical to before")
ok(all(w not in json.dumps(after) for w in ("fresh words from today", "fresh note", "fresh question", "today topic")),
   "today's words are gone from the mood tables")
ok(history._pending() == [], "nothing is left to clear")
ok(history.tick(at(2026, 12, 25, 5, 0)) is None, "and off means off: nothing else runs")
ok(S["m6"] not in event_ids(), "today's unsorted message was deleted at once")

print("\nCheck-in proof deletion")


def seed_proof():
    samples = [
        ("m1", at(2026, 12, 10, 10)),
        ("m2", at(2026, 12, 10, 14)),
        ("m3", at(2026, 12, 11, 0, 10)),
        ("m6", at(2026, 12, 22, 9)),
        ("ancient", at(2026, 8, 2, 9)),
    ]
    c = connect(proof.DB)
    try:
        c.executescript(proof.SCHEMA)
        for mid, when in samples:
            c.execute("insert into messages values (?, ?, ?, ?, '[]')", (mid, when, mid, "fixture wording " + mid))
            c.execute("insert into checkins values (?, ?, '{}', ?)",
                      (mid, when + proof.KEEP_S, json.dumps([(mid, when, mid, {"value": -0.9})])))
        c.execute("insert into checkins values ('mixed', ?, '{}', ?)",
                  (NOW + 60, json.dumps([("m1", samples[0][1], None, {}), ("m2", samples[1][1], "m2", {})])))
    finally:
        c.close()


for selection, expected in (({"chat_id": "chatA"}, {"m2", "m6", "ancient"}),
                            ({"day": D}, {"m3", "m6", "ancient"}),
                            ({"day": TODAY}, {"m1", "m2", "m3", "ancient"})):
    seed()
    seed_proof()
    pv = history.preview(**selection, now=NOW)
    st, rep = history.delete(pv["token"], now=NOW + 1)
    ok(st == 200 and rep["ok"], "History delete with proof: %s" % selection)
    ok(ids(proof.DB, "messages", "message_id") == expected, "only selected raw proof is erased")
    expected_checkins = expected | ({"mixed"} if "m1" in expected else set())
    ok(ids(proof.DB, "checkins", "source_id") == expected_checkins, "check-ins using erased contributors are erased")


def fail_proof_delete(sid):
    if sid == "saved_wording":
        raise RuntimeError("interrupted proof deletion")


seed()
seed_proof()
pv = history.preview(chat_id="chatA", now=NOW)
history._TEST_HOOK = fail_proof_delete
try:
    st, rep = history.delete(pv["token"], now=NOW + 1)
finally:
    history._TEST_HOOK = None
ok(st == 200 and not rep["ok"] and "saved_wording" in rep["failed"], "reports interrupted proof deletion")
ok(SEEDED["m1"] in event_ids() and "m1" in ids(proof.DB, "messages", "message_id"),
   "interrupted chat deletion preserves proof and the message links for a retry")
pv = history.preview(chat_id="chatA", now=NOW + 2)
st, rep = history.delete(pv["token"], now=NOW + 3)
ok(st == 200 and rep["ok"] and "m1" not in ids(proof.DB, "messages", "message_id"), "retry erases the proof")

seed()
seed_proof()
history.set_months(3)
age = history.prune(now=NOW)
ok(not age["failed"], "History age deletion with proof")
ok(ids(proof.DB, "messages", "message_id") == {"m1", "m2", "m3", "m6"}, "age deletes only older proof messages")
ok(ids(proof.DB, "checkins", "source_id") == {"m1", "m2", "m3", "m6", "mixed"}, "age deletes older check-in records")

# ================================================================ 12. static: no mood, no model tool, no paywall
print("\n12. static")
import ast  # noqa: E402
for mod in ("core/rivia_history.py", "doors/rivia_history_app.py"):
    src = open(os.path.join(str(_paths.CODE), mod), encoding="utf-8").read()
    mods = set()
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.Import):
            mods.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            mods.add(node.module.split(".")[0])
    bad = {"rivia_emotion", "baseline", "rivia_drift", "rivia_appraisal", "rivia_skills", "rivia_toggles", "rivia_trust",
           "rivia_registry", "rivia_tools", "fastmcp", "mcp", "rivia_gcal", "rivia_google", "rivia_embed"}
    ok(not (mods & bad), "%s imports no mood, baseline, switch, model-tool or Google code: %s" % (mod, sorted(mods & bad)))
    low = src.lower()
    ok(all(w not in low for w in ("paywall", "billing", "subscription", "purchase")), "%s has no paywall words" % mod)
    ok("emotion.db" not in src, "%s names no mood database" % mod)
reg = open(os.path.join(str(_paths.CODE), "doors/rivia_registry.py"), encoding="utf-8").read()
ok("rivia_history" not in reg and "history_delete" not in reg, "Rivia's tool registry knows nothing of it: she has no tool for it")
ok(not any(name in reg for name in ("delete_history", "prune_history")), "no tool name for it")
hist_src = open(os.path.join(str(_paths.CODE), "core/rivia_history.py"), encoding="utf-8").read()
ok("shutil.copy" not in hist_src and "copyfile" not in hist_src and "backup(" not in hist_src,
   "nothing in it copies a file: today.db is never copied")

print("\n%d checks, %d failed" % (CHECKS, FAILED))
if FAIL_LABELS:
    print("FAILED:", FAIL_LABELS)
sys.exit(1 if FAILED else 0)
