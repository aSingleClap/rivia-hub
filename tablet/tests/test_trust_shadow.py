"""Emotion spec Step 6, all pieces together in shadow. Fake clock, throwaway RIVIA_DIR, never touches ~/rivia.
Dec 6 (refactor piece 2): her day plans were her predictions; with scheduling gone there are none to judge.
  1. a tick works with no plans; the old judged-prediction tables are dropped
  2. the two scores (making things up, following rules); thumbs and praise are not scored (Dec 7, D3 follow-up)
  3. your corrections (a wrong or made-up answer, an ignored rule) lower "her answers in chat", and a flag and caution line go on under 0.70
  4. the old trust number and unlock ladder are retired (Dec 7, piece 3b): the state row carries neither
  5. the off switch: areas start over; a state row on change or hourly
  6. the collector runs it after Step 5, can switch it off, keeps collecting when it breaks; body.db only
  7. refuses emotion.db; no fear words in anything it logs
    python test_trust_shadow.py
"""
import json, os, sqlite3, sys, tempfile
from datetime import datetime

import _paths  # tests/_paths.py: the one place tests learn where the code is
_paths.add_code_to_path()
TMP = tempfile.mkdtemp()
RIVIA = os.path.join(TMP, "rivia")
os.makedirs(RIVIA, exist_ok=True)
os.environ.update(HOME=TMP, RIVIA_DIR=RIVIA, RIVIA_HOME=RIVIA)
for k in ("RIVIA_BODY_SHADOW", "RIVIA_PLAN_SHADOW", "RIVIA_TRUST_SHADOW", "RIVIA_TRUST_KILL"):
    os.environ.pop(k, None)
import rivia_toggles as _tg  # noqa: E402
# Dec 4: Layers 4 and 5 write her mood when live (test_live.py checks that). This test checks Step 6 in
# shadow, so both are off here and "nothing but body.db" still holds.
_tg.set_switch("l4.live", False, door="app_button", note="test")
_tg.set_switch("l5.live", False, door="app_button", note="test")

import rivia_time as rt  # noqa: E402
import rivia_body_collect as bc  # noqa: E402
import rivia_progress as pr  # noqa: E402
import rivia_satisfaction as sat  # noqa: E402
import rivia_trust as trust  # noqa: E402
import rivia_trust_shadow as ts  # noqa: E402

TZ = pr.TZ
MIN, HOUR, DAY = 60, 3600, 86400
COUNT = {"n": 0}


def ok(cond, label):
    assert cond, label
    COUNT["n"] += 1
    print("  ok ·", label)


def t(day, hhmm):
    h, m = map(int, hhmm.split(":"))
    return int(datetime.fromisoformat(day).replace(hour=h, minute=m, tzinfo=TZ).timestamp())


con = bc.db_open()

print("1. no plans to judge")
legacy = sqlite3.connect(":memory:")
legacy.execute("create table trust_predictions(pred_id text primary key)")
legacy.execute("create table trust_days(day text primary key)")
r0 = ts.shadow_tick(legacy, t("2026-12-01", "12:00"))
ok("judged" not in r0 and "scores" in r0 and "satisfaction" not in r0, "a tick works with nothing to judge")
ok(legacy.execute("select count(*) from sqlite_master where name in ('trust_predictions', 'trust_days')")
   .fetchone()[0] == 0, "an older body.db's judged-prediction tables are dropped")
ok(not hasattr(ts, "recent_days") and not hasattr(ts, "judge_and_store"), "the day-plan judging is gone")

print("2. thumbs and praise are not scored")
A, B, C = "2026-12-01", "2026-12-02", "2026-12-03"
sat.add(con, "thumb", 1, door="app_button", day=C, now=t(C, "18:00"), message_id="m-c", text="Nice")
T1 = t("2026-12-04", "13:00")
r = ts.shadow_tick(con, T1)
ok("satisfaction" not in r and set(r["scores"]) <= {"hallucination", "rule_following"},
   "no satisfaction number: the row carries only the two scores")
ok(r["confidence"] == {}, "and a thumbs up moves no confidence")

print("3. sure about her answers in chat, flags")
for i, d in enumerate((A, B, C)):
    sat.add(con, "words", -1, door="app_words", day=d, now=t(d, "19:00"), message_id="m-w%d" % i,
            note="heard: that's wrong")
r = ts.shadow_tick(con, T1 + 60)
ok(set(r["confidence"]) == {"chat"}, "every correction is about her answers in chat: %r" % list(r["confidence"]))
ok(r["confidence"]["chat"]["value"] < 0.70, "three bad days: under 0.70 (%.2f)" % r["confidence"]["chat"]["value"])
ok([f["area"] for f in r["flags"]] == ["chat"] and r["flags"][0]["say"] == "double-check her answers in chat",
   "flagged in plain words")
ok(r["caution"] == ["verify before answering about her answers in chat"], "the caution line for her instructions")
ok(any(a["kind"] == "flag_on" for a in trust.actions(con, 50)), "the flag going on is in the log, with why")

print("4. the old trust number and unlock ladder are retired")
ok("trust" not in r and "ladder" not in r, "the state row carries no trust number and no unlock ladder")
ok(not any(a["kind"] in ("would_bring_up", "paused", "resumed") for a in trust.actions(con, 50)),
   "nothing about unlocks is logged")
old = dict(r, at=r["at"] - 1, trust={"value": 0.2}, ladder={"speak_up": {"state": "earning"}})
con.execute("insert or replace into trust_state values(?,?)", (old["at"], json.dumps(old)))
r = ts.shadow_tick(con, T1 + 90)
ok("trust" not in r and ts.last_state(con).get("trust") is None, "an older row with trust in it is just superseded")

print("5. the off switch")
K = T1 + 2 * DAY
trust.set_kill(True, door="app_button", now=K, con=con)
r = ts.shadow_tick(con, K + 60)
ok(r["killed"], "the off switch reads on")
ok(r["confidence"] == {}, "areas start over")
trust.set_kill(False, door="app_button", now=K + 120, con=con)
ok(not ts.shadow_tick(con, K + 180)["killed"], "cleared")
n = con.execute("select count(*) from trust_state").fetchone()[0]
ts.shadow_tick(con, K + 240)
ok(con.execute("select count(*) from trust_state").fetchone()[0] == n, "no change: no new state row")
ts.shadow_tick(con, K + 240 + HOUR)
ok(con.execute("select count(*) from trust_state").fetchone()[0] == n + 1, "but one an hour anyway")

print("6. the collector")
HEALTHY = {"response_time": 200.0, "temperature": 30.0, "memory_used": 55.0, "storage_free": 60.0, "battery": 100.0,
           "error_rate": 0.0, "tool_failure_rate": 0.0, "failed_connections": 0.0, "tunnel_unreachable": 0.0,
           "restarts": 0.0}
fake_read = lambda cursor=None, window_s=None: (dict(HEALTHY), {}, None)  # noqa: E731
now = t("2026-12-20", "13:00")
rt.now_s = lambda: now
before = set(os.listdir(RIVIA))
out = bc.collect_once(con=con, now=now, read=fake_read)
ok(out["ok"] and "plan" in out and "trust" in out and "trust_error" not in out, "one tick: dials, progress, then trust")
ok(set(os.listdir(RIVIA)) - before <= {"body.db", "body.db-wal", "body.db-shm"}, "it wrote nothing but body.db")
os.environ["RIVIA_TRUST_SHADOW"] = "0"
out = bc.collect_once(con=con, now=now + 60, read=fake_read)
ok(out["ok"] and "trust" not in out and "plan" in out, "RIVIA_TRUST_SHADOW=0 turns Step 6 off; the rest goes on")
os.environ.pop("RIVIA_TRUST_SHADOW")
real = ts.shadow_tick
ts.shadow_tick = lambda *a, **k: 1 / 0
out = bc.collect_once(con=con, now=now + 120, read=fake_read)
ts.shadow_tick = real
ok(out["ok"] and out.get("trust_error") == "ZeroDivisionError" and "plan" in out, "a broken Step 6 tick is noted; "
   "the reading, dials and progress still land")

print("7. guards")
e = sqlite3.connect(os.path.join(TMP, "emotion.db"))
try:
    ts.shadow_tick(e, now)
    ok(False, "refuse emotion.db")
except ValueError:
    ok(True, "refuses an emotion.db connection")
ok(not os.path.exists(os.path.join(RIVIA, "emotion.db")), "no emotion.db in the Rivia folder")
logged = json.dumps(trust.actions(con, 500)).lower() + json.dumps(ts.last_state(con)).lower()
ok(not any(w in logged for w in ("fear", "scared", "afraid")), "no fear words in anything logged")

print("\n%d checks passed" % COUNT["n"])
