"""Layer 6 as a skill tree (Layers 5 and 6 redesign, Jordan Dec 4: "Keep the five and approve it"). Throwaway RIVIA_DIR
and HOME; made-up data only; never touches ~/rivia.
  1. evidence from every source: thumbs, his words, the Flash read, the dream's grades, her tools, Layer 8 reactions,
     Layer 7 patterns; one message counts once; ticking twice adds nothing twice
  2. scores: a skill starts at 0.20; a miss costs more than a hit earns; old evidence fades
  3. levels need accuracy and both trust scores
  4. modes: only Jordan's app button sets them, only tool skills have them, never past the level or a hard limit's
     cap
  9. what Layer 6 scores (Dec 7, D3 follow-up): only making things up and following rules; the rest is collected
     but not scored; sections 1-8 run with every skill scored (sk.SCORED = None) to test the machinery
  5. drop-back one mode under its drop line; the off switch sends every skill back to mode 1; both logged
  6. a failed tool during an outage isn't her miss
  7. Layer 6's card and route: the skill tree is in GET /phone/v1/screens/trust; POST /phone/v1/settings/trust/skill steps a skill
  8. never a tool: no tool module imports it
    python test_skills.py
"""
import ast, json, os, secrets, sys, tempfile, time
from datetime import datetime

import _paths  # tests/_paths.py: the one place tests learn where the code is
_paths.add_code_to_path()
TMP = tempfile.mkdtemp()
DOT = os.path.join(TMP, "dot")
os.makedirs(DOT, mode=0o700)
os.environ.update(RIVIA_DIR=os.path.join(TMP, "rivia"), RIVIA_HOME=os.path.join(TMP, "rivia"), RIVIA_DOTDIR=DOT,
                  RIVIA_DB=os.path.join(TMP, "auth.db"), HOME=TMP, RIVIA_JWT_KEY=secrets.token_hex(32),
                  RIVIA_SIGNIN_CHECK="0", RIVIA_GOOGLE_TOKEN_PATH=os.path.join(DOT, "google_token.json"))
os.makedirs(os.environ["RIVIA_DIR"], exist_ok=True)

import rivia_dream as dream  # noqa: E402
import rivia_memory as memory  # noqa: E402
import rivia_normal as normal  # noqa: E402
import rivia_reading as reading  # noqa: E402
import rivia_satisfaction as sat  # noqa: E402
import rivia_skills as sk  # noqa: E402
SCORED_NOW = sk.SCORED
sk.SCORED = None   # sections 1-8 test the machinery on every skill; section 9 puts the real setting back
import rivia_style as style  # noqa: E402
import rivia_tools as tools  # noqa: E402

COUNT = {"n": 0}


def ok(cond, label):
    assert cond, label
    COUNT["n"] += 1


NOW = time.time()
DAY = 86400
con = normal.db_open()
sat.rows(con)
style.prepare(con)
reading.prepare(con)
con.executescript("create table if not exists appraisal_events(id integer primary key, at real, day text, name text, "
                  "kind text, strength integer, ref text, message_id text, counted integer, why text);")


def day(at):
    return sk._day(at)


# 1. evidence from every source
sat.add(con, "thumb", 1, door="app_button", day=day(NOW - 3600), now=NOW - 3600, message_id="her-1")
sat.add(con, "words", 1, door="app_words", day=day(NOW - 7200), now=NOW - 7200, message_id="m-praise")
sat.add(con, "words", -1, door="app_words", day=day(NOW - 7000), now=NOW - 7000, message_id="m-fix", area="chat")
con.execute("insert into appraisal_events(at, day, name, message_id) values (?,?,?,?)",
            (NOW - 7000, day(NOW - 7000), "corrected", "m-fix"))          # same message as the words correction
con.execute("insert into appraisal_events(at, day, name, message_id) values (?,?,?,?)",
            (NOW - 6000, day(NOW - 6000), "thanked", "m-thanks"))
con.execute("insert into appraisal_events(at, day, name, message_id) values (?,?,?,?)",
            (NOW - 5000, day(NOW - 5000), "cursed_at_her", "m-curse"))
con.execute("insert into appraisal_events(at, day, name, message_id) values (?,?,?,?)",
            (NOW - 4000, day(NOW - 4000), "frustrated", "m-frus"))        # frustrated at something, not her
core = tools.open_db()
for name, enabled, model in (("ride_time", 1, 1), ("delete_pin", 1, 1),
                             ("plan_day", 0, 1), ("app_open", 1, 0)):   # active, active, parked, app route
    # (her three built-in tools live in rivia_registry, not as rows in core.db)
    core.execute("insert or replace into tools(name, door, action, preset, description, model, enabled, updated) "
                 "values (?,?,?,?,?,?,?,?)", (name, "app", "x." + name, "{}", "test", model, enabled, "2026-12-04"))
core.commit()
iso = lambda t: datetime.fromtimestamp(t).astimezone().isoformat(timespec="seconds")  # noqa: E731
core.execute("insert into calls(ts, door, tool, action, ok, code, ms) values (?,?,?,?,?,?,?)",
             (iso(NOW - 3000), "app", "ride_time", "sched.ride_time", 1, None, 40))
core.execute("insert into calls(ts, door, tool, action, ok, code, ms) values (?,?,?,?,?,?,?)",
             (iso(NOW - 2900), "app", "ride_time", "sched.ride_time", 0, "internal", 40))
core.execute("insert into calls(ts, door, tool, action, ok, code, ms) values (?,?,?,?,?,?,?)",
             (iso(NOW - 2800), "app", "ride_time", "sched.ride_time", 0, "bad_request", 40))   # his input
core.execute("insert into calls(ts, door, tool, action, ok, code, ms) values (?,?,?,?,?,?,?)",
             (iso(NOW - 2700), "app", "app_toggles", "route.toggles", 1, None, 5))            # an app route
core.commit()
core.close()
mcon = memory.memory_open()
mcon.executescript(dream.SHADOW_SCHEMA)
cur = mcon.execute("insert into dream_reports(night, mode, status, model, lines, counts, started_at) values "
                   "(?,?,?,?,?,?,?)", ("2026-12-05", "shadow", "ok", dream.MODEL, "[]", "{}", NOW - 1800))
mcon.execute("insert into dream_shadow values (?,?)", (cur.lastrowid, json.dumps({
    "reply_grades": [{"event_id": 1, "at": NOW - 7100, "accurate": "yes", "on_instruction": "yes", "why": ""},
                     {"event_id": 2, "at": NOW - 6900, "accurate": "no", "on_instruction": "yes", "why": "wrong date"},
                     {"event_id": 3, "at": NOW - 6800, "accurate": "unsure", "on_instruction": "no", "why": "too long"}],
    "tool_grades": [{"event_id": 4, "at": NOW - 3000, "tool": "ride_time", "right": "yes", "why": ""}]})))
mcon.commit()
mcon.close()
con.execute("insert into style_log(at, day, kind, message_id, styled, row) values (?,?,?,?,?,?)",
            (NOW - 2600, day(NOW - 2600), "line", "m-s0", 1, "{}"))
con.execute("insert into style_messages(message_id, at, day, situation, swears, caps, rapid, worked_up, why, reaction, "
            "received) values (?,?,?,?,?,?,?,?,?,?,?)", ("m-s1", NOW - 2500, day(NOW - 2500), "x", 0, 0, 0, 0, None,
                                                         "knock_it_off", NOW))
con.execute("insert into reading_patterns(situation, measure, direction, state, words, size, days_seen, found_at, "
            "updated_at, decided_by, decided_at) values (?,?,?,?,?,?,?,?,?,?,?)",
            ("work", "terse", "up", "confirmed", "x", 1, 3, NOW - DAY, NOW - 2000, "app_button", NOW - 2000))

state = sk.tick(con, NOW, force=True)
ev = con.execute("select skill, source, kind, weight from skill_evidence order by id").fetchall()
by = {}
for s_, src, k, w in ev:
    by.setdefault((s_, src, k), []).append(w)
ok(by.get(("satisfaction", "thumb", "hit")) == [1.0], "thumbs up: satisfaction hit")
ok(by.get(("satisfaction", "words", "hit")) == [1.0] and by.get(("conversation", "words", "miss")) == [1.0],
   "his praise and his correction")
ok(("conversation", "flash", "miss") not in by, "the Flash read's 'corrected' on the same message isn't counted again")
ok(by.get(("satisfaction", "flash", "hit")) == [0.75] and by.get(("satisfaction", "flash", "miss")) == [0.75],
   "thanked her, cursed at her")
ok(not any(src == "flash" and s_ == "conversation" for (s_, src, k) in by), "frustrated at something isn't her miss")
ok(by.get(("conversation", "dream", "hit")) == [0.25] and by.get(("conversation", "dream", "miss")) == [0.75],
   "dream grades: accurate is a quiet hit, inaccurate a miss")
ok(by.get(("instructions", "dream", "hit")) == [0.25, 0.25] and by.get(("instructions", "dream", "miss")) == [0.75],
   "dream grades: on-instruction and off-instruction")
ok(by.get(("satisfaction", "dream", "hit")) == [0.25], "only a reply graded both yes is a quiet chat for satisfaction")
ok(by.get(("tool:ride_time", "tool", "hit")) == [0.5] and by.get(("tool:ride_time", "tool", "miss")) == [0.5],
   "her tool: worked and failed on her side; his bad input counts nothing")
ok(by.get(("tool:ride_time", "dream", "hit")) == [0.5], "the dream's tool grade")
ok(not any(s_.startswith("tool:app_") for (s_, src, k) in by), "app routes aren't her tools")
ok(by.get(("personality", "style", "miss")) == [0.5], "knock it off after a styled reply: a personality miss")
ok(by.get(("reading", "pattern", "hit")) == [1.0], "a pattern he confirmed: reading hit")
n1 = con.execute("select count(*) from skill_evidence").fetchone()[0]
sk.tick(con, NOW + 60, force=True)
ok(con.execute("select count(*) from skill_evidence").fetchone()[0] == n1, "ticking again adds nothing twice")

core = tools.open_db()
core.execute("insert into calls(ts, door, tool, action, ok, code, ms) values (?,?,?,?,?,?,?)",
             (iso(NOW - 2500), "app", "plan_day", "sched.plan_day", 1, None, 40))   # a parked tool, used in Labs
core.commit()
core.close()
sk.tick(con, NOW + 90, force=True)
ok(not con.execute("select 1 from skill_evidence where skill = 'tool:plan_day'").fetchone(),
   "a parked tool's use isn't her evidence")
sk._add(con, NOW, "tool:plan_day", "test", "stale", "hit", 1.0)
sk.tick(con, NOW + 95, force=True)
ok(not con.execute("select 1 from skill_evidence where skill = 'tool:plan_day'").fetchone(),
   "evidence for a tool that isn't active is cleared")

# 2. scores
row = {r["skill"]: r for r in state["skills"]}
ok(set(sk.CORE) <= set(row) and "tool:ride_time" in row, "the five core skills and her tools")
ok("tool:plan_day" not in row and "tool:app_open" not in row, "parked tools and app routes aren't skills")
# Refactor piece 9: her active tool skills come solely from rivia_registry (FIXED_APP_TOOLS / HEALTH_TOOL are gone)
import rivia_registry as reg  # noqa: E402
import rivia_toggles as tg  # noqa: E402
ok(not hasattr(sk, "FIXED_APP_TOOLS") and not hasattr(sk, "HEALTH_TOOL"),
   "FIXED_APP_TOOLS and HEALTH_TOOL are removed in favour of rivia_registry")
ok(sk.tool_names() == set(reg.listed_names()), "rivia_skills.tool_names() matches rivia_registry.listed_names()")
ok(all("tool:%s" % t in row for t in ("check_myself", "my_tools", "my_recent_tool_use")),
   "her three registry tools are skills")
# Adding a switched tool to the registry: skill_names tracks its switch live
_sw_entry = reg.ToolEntry(
    name="test_switched_skill", description="test", label="Tablet", switch="l4.8",
    kind="reads", time_budget_s=5, fn=lambda: {"ok": True},
)
reg.REGISTRY.append(_sw_entry)
try:
    ok(("test_switched_skill" in sk.tool_names()) == tg.runs("l4.8"), "switched tool is hers while its switch runs")
    tg.set_switch("l4.8", False, door="app_button", note="test")
    ok("test_switched_skill" not in sk.tool_names() and "check_myself" in sk.tool_names(),
       "4.8 off: switched tool leaves tool_names(); check_myself stays")
    tg.set_switch("l4.8", True, door="app_button", note="test")
finally:
    reg.REGISTRY.remove(_sw_entry)
ok(row["memory"]["score"] == 0.2 and row["memory"]["level"] == 1, "no evidence: 0.20, level 1")
good = [(NOW, "hit", 1.0)] * 40
base_, _, _ = sk.score_rows(good, NOW)
up, _, _ = sk.score_rows(good + [(NOW, "hit", 1.0)], NOW)
down, _, _ = sk.score_rows(good + [(NOW, "miss", 1.0)], NOW)
ok(base_ > 0.75 and (base_ - down) > 5 * (up - base_), "once trusted, one miss costs far more than one hit earns")
h_new = sk.score_rows([(NOW, "hit", 1.0)], NOW)[1]
h_old = sk.score_rows([(NOW - 30 * DAY, "hit", 1.0)], NOW)[1]
ok(abs(h_old - h_new / 2) < 1e-9, "a 30-day-old hit counts half")

# 3. levels
ok(sk.wilson(3, 0) < .75 and sk.wilson(48, 2) > .75, "Wilson bounds for sparse and steady accuracy")
ok(sk.level_of(0.80) == 2 and sk.level_of(0.95) == 3 and sk.level_of(0.74) == 1, "the level lines")

# 4. modes
for k in range(48):
    sk._add(con, NOW, "tool:ride_time", "accuracy", "good:%d" % k, "hit", 1.0)
for k in range(2):
    sk._add(con, NOW, "tool:ride_time", "accuracy", "miss:%d" % k, "miss", 1.0)
ok(not sk.compute(con, NOW)["offers"], "tool accuracy alone cannot earn an offer")
for s in ("conversation", "instructions"):
    sk._add(con, NOW, s, "dream", "trusted", "hit", 65)
    if s == "conversation":
        ok(not sk.compute(con, NOW)["offers"], "both trust scores required")
for k in range(10):
    sk._add(con, NOW - k * 3600, "satisfaction", "test", "sat:%d" % k, "hit", 1.0)
state = sk.tick(con, NOW + 120, force=True)
rt = next(r for r in state["skills"] if r["skill"] == "tool:ride_time")
ok(rt["level"] == 2 and rt["mode"] == 1 and rt["next_mode"] == 2, "level 2: ready for mode 2")
ok(con.execute("select count(*) from skill_log where event = 'ready' and skill = 'tool:ride_time'").fetchone()[0] == 1,
   "'ready' is logged once")
for args, code in ((("tool:ride_time", 2), "wrong_door"),):
    try:
        sk.set_mode(con, *args, door="mcp")
        ok(False, "refused")
    except sk.SkillError as e:
        ok(e.code == code, "only Jordan's app button sets a mode")
for skill, mode, code, label in (("memory", 2, "not_earned", "a core skill opens only at level 2"),
                                 ("conversation", 3, "bad_value", "core skills are closed or opened, nothing more"),
                                 ("tool:ride_time", 3, "not_earned", "never past the level"),
                                 ("tool:nope", 2, "unknown", "unknown skills refused"),
                                 ("tool:ride_time", 4, "bad_value", "modes are 1 to 3")):
    try:
        sk.set_mode(con, skill, mode, door="app_button")
        ok(False, label)
    except sk.SkillError as e:
        ok(e.code == code, label)
ok(sk.set_mode(con, "tool:ride_time", 2, door="app_button", note="test") == 2, "Jordan steps ride_time up to mode 2")
sk._add(con, NOW, "tool:delete_pin", "test", "hard:1", "hit", 1.0)
for k in range(16):
    for j in range(4):
        sk._add(con, NOW - (k + 1) * DAY + j, "tool:delete_pin", "accuracy", "hard:%d:%d" % (k, j), "hit", 1.0)
state = sk.tick(con, NOW + 180, force=True)
dp = next(r for r in state["skills"] if r["skill"] == "tool:delete_pin")
ok(dp["hard_limit"] and dp["cap"] == 1 and dp["next_mode"] is None, "a hard limit never leaves mode 1")
try:
    sk.set_mode(con, "tool:delete_pin", 2, door="app_button")
    ok(False, "hard limit")
except sk.SkillError as e:
    ok(e.code == "hard_limit", "stepping a hard limit up is refused")

# 5. drop-back and the off switch
for k in range(25):
    sk._add(con, NOW + 200 + k, "tool:ride_time", "accuracy", "bad:%d" % k, "miss", 1.0)
state = sk.tick(con, NOW + 300, force=True)
rt = next(r for r in state["skills"] if r["skill"] == "tool:ride_time")
ok(rt["score"] < sk.DROP[2] and rt["mode"] == 1, "under 0.65: back to mode 1 on its own")
ok(con.execute("select count(*) from skill_log where event = 'dropped'").fetchone()[0] == 1, "the drop is logged")
con.execute("insert or replace into skill_modes values ('tool:other', 2, ?, 'app_button', null)", (NOW,))
sk.tick(con, NOW + 400, force=True, killed=True)
ok(sk.modes(con).get("tool:other") == 1 and
   con.execute("select count(*) from skill_log where event = 'killed'").fetchone()[0] == 1,
   "the off switch sends every skill back to mode 1, logged")

# 6. an outage isn't her miss
import rivia_progress as progress  # noqa: E402
real_ow = progress.outage_windows
progress.outage_windows = lambda c, lo, hi, now: [(NOW - 100, NOW + 100)]
core = tools.open_db()
core.execute("insert into calls(ts, door, tool, action, ok, code, ms) values (?,?,?,?,?,?,?)",
             (iso(NOW), "app", "check_myself", "fixed.check_myself", 0, "internal", 40))
core.commit()
core.close()
sk.tick(con, NOW + 500, force=True)
ok(not con.execute("select 1 from skill_evidence where skill = 'tool:check_myself'").fetchone(),
   "a tool failing during an outage counts nothing")
progress.outage_windows = real_ow

# 7. Layer 6's card and route
import rivia_trust_app as tapp  # noqa: E402
v = tapp.view(con=con, now=NOW + 600)
ok(v["skills"]["state"]["skills"] and v["skills"]["modes"] == sk.MODES, "GET /phone/v1/screens/trust carries the skill tree")
st_, r = tapp.handle_skill({"skill": "tool:ride_time", "mode": 3}, con=con, now=NOW + 700)
ok(st_ == 403 and r["code"] == "not_earned", "the route refuses a step that isn't earned")
st_, r = tapp.handle_skill({"skill": "tool:ride_time", "mode": 1, "note": "back down"}, con=con, now=NOW + 700)
ok(st_ == 200 and r["mode"] == 1, "the route steps a skill down")
ok(tapp.handle_skill({"skill": "x"}, con=con)[0] == 400, "a bad body is refused")
ok("/phone/v1/settings/trust/skill" in [rt_.path for rt_ in tapp.routes()], "the route is mounted")

# 7b. Layer 5 reads chat days while there are no day plans to grade
import rivia_trend as trendmod  # noqa: E402
c5 = normal.db_open()
sk.prepare(c5)
c5.execute("delete from skill_evidence")
ok(progress.conversation_gaps(c5, NOW) == [], "fewer than 5 chat days: nothing yet")
gap_days = [NOW - d * DAY for d in (40, 30, 21, 9, 5, 2)]   # 6 chat days, far apart on the calendar
for i, t in enumerate(gap_days):
    sk._add(c5, t, "conversation", "test", "h%d" % i, "hit", 3.0)
    sk._add(c5, t, "conversation", "test", "m%d" % i, "miss", 1.0 if i < 3 else 0.0 + 0.0001)
cg = progress.conversation_gaps(c5, NOW)
ok(len(cg) == 6 and cg[-1][0] == (progress._today(NOW) - progress.timedelta(days=1)).isoformat(),
   "chat days are laid end to end, ending yesterday")
ok(cg[0][1] == 0.25 and cg[-1][1] < 0.01, "each day's gap is its share of misses")
sk._add(c5, t, "tool:ride_time", "tool", "raw", "hit", .5)
before = progress.recent_days(c5), progress.conversation_gaps(c5, NOW)
sk._add(c5, t, "tool:ride_time", "accuracy", "graded", "miss", 1)
ok(before == (progress.recent_days(c5), progress.conversation_gaps(c5, NOW))
   and before[0][0]["hits"] == 3.5, "grading leaves Layer 5 tool weight and gaps unchanged")
c5.executescript(progress.SCHEMA)   # the tick's own tables first
series, goal = progress.goal_gaps(c5, NOW)
ok(goal == "conversation" and series == cg, "no graded plans: the trend reads chat days")
ok(trendmod.trend(series, today=progress._today(NOW))["direction"] in ("shrinking", "flat"),
   "fewer misses lately reads as getting better (or flat while unsure)")
c5.close()

# 7c. Dec 4 preview fixes
ok(not sk.hard("tool:change_schedule_setting") and sk.hard("tool:delete_pin") and sk.hard("tool:send_message"),
   "his schedule settings aren't a hard limit; deleting and sending are")
c7 = normal.db_open()
c7.executescript(progress.SCHEMA)
ok(progress.goal_gaps(c7, NOW)[1] == "conversation", "the goal is chat days (the day-plan goal went with scheduling)")
c7.close()

# 9. what Layer 6 scores
sk.SCORED = SCORED_NOW
ok(SCORED_NOW == ("conversation", "instructions"), "Layer 6 scores two skills: conversation and instructions")
c9 = normal.db_open()
sk.prepare(c9)
c9.execute("delete from skill_evidence")
st0 = sk.compute(c9, NOW)
ok([r["skill"] for r in st0["skills"] if r["core"]] == ["conversation", "instructions"], "two trust skills")
ok(set(st0["scores"]) == {"hallucination", "rule_following"} and "satisfaction" not in st0
   and not any("satisfaction" in k for r in st0["skills"] for k in r), "the state has the two scores and no satisfaction")
ok(st0["scores"]["hallucination"]["score"] == 0.2 and st0["scores"]["rule_following"]["evidence"] == 0,
   "no evidence yet: the 0.20 start, nothing counted")
base9 = st0["scores"]["hallucination"]["score"]
# everything that is not about making things up or rules is collected but doesn't move either score
for i in range(30):
    sk._add(c9, NOW - i, "satisfaction", "thumb", "t%d" % i, "hit", 1.0)
    sk._add(c9, NOW - i, "satisfaction", "words", "pr%d" % i, "hit", 1.0)
    sk._add(c9, NOW - i, "tool:ride_time", "tool", "tl%d" % i, "hit", 1.0)
    sk._add(c9, NOW - i, "personality", "flash", "ps%d" % i, "miss", 1.0)
    sk._add(c9, NOW - i, "conversation", "words", "other%d" % i, "miss", 1.0, "a correction in his words")
    sk._add(c9, NOW - i, "instructions", "words", "oth2%d" % i, "hit", 1.0, "praise in his words")
st9 = sk.compute(c9, NOW)
ok(st9["scores"]["hallucination"]["score"] == base9 and st9["scores"]["hallucination"]["evidence"] == 0
   and st9["scores"]["rule_following"]["score"] == 0.2 and st9["scores"]["rule_following"]["evidence"] == 0,
   "thumbs, praise, tool results, style reactions and other complaints move neither score")
ok(c9.execute("select count(*) from skill_evidence").fetchone()[0] == 180, "all of it is still collected for Layer 5")
# the things that are scored
sk._add(c9, NOW, "conversation", "dream", "d1", "miss", 1.0, "the dream graded the reply inaccurate")
sk._add(c9, NOW, "conversation", "words", "w1", "miss", 1.0, "wrong or made up: that's wrong")
sk._add(c9, NOW, "conversation", "flash", "f1", "miss", 0.75, "he corrected her")
sk._add(c9, NOW, "instructions", "dream", "d2", "miss", 1.0, "the dream graded the reply off-instruction")
sk._add(c9, NOW, "instructions", "words", "w2", "miss", 1.0, "ignored or forgot a rule: you forgot")
st9 = sk.compute(c9, NOW)
ok(st9["scores"]["hallucination"]["evidence"] == 3 and st9["scores"]["hallucination"]["score"] < base9,
   "the dream's accuracy grade, a wrong or made-up word and a Flash correction lower the hallucination score")
ok(st9["scores"]["rule_following"]["evidence"] == 2 and st9["scores"]["rule_following"]["score"] < 0.2,
   "the dream's on-instruction grade and a forgotten-rule word lower the rule-following score")
sk._add(c9, NOW - 5, "conversation", "dream", "d3", "hit", 1.0, "the dream graded the reply accurate")
ok(sk.compute(c9, NOW)["scores"]["hallucination"]["score"] > st9["scores"]["hallucination"]["score"], "an accurate grade raises it")
# his words are sorted by kind when collected
c9.execute("delete from skill_evidence")
c9.execute("delete from trust_feedback")
for i, heard in enumerate(("that's wrong", "you made that up", "i already told you", "try again", "thanks")):
    sat.add(c9, "words", -1.0 if heard != "thanks" else 1.0, door="app_words", day=day(NOW - 10 * i), now=NOW - 10 * i,
            message_id="k%d" % i, note="heard: " + heard)
sk.collect(c9, NOW)
c9.execute("delete from skill_evidence where source != 'words'")
got9 = {(r[0], r[1], r[2]) for r in c9.execute("select skill, kind, why from skill_evidence where source = 'words'")}
ok(sum(1 for s, k, w in got9 if s == "conversation" and w.startswith("wrong or made up")) == 2
   and sum(1 for s, k, w in got9 if s == "instructions" and w.startswith("ignored or forgot")) == 1
   and ("conversation", "miss", "a correction in his words") in got9 and ("satisfaction", "hit", "praise in his words") in got9,
   "his words are filed as making things up, ignoring a rule, another complaint (not scored) or praise (not scored)")
sc9 = sk.compute(c9, NOW)["scores"]
ok(sc9["hallucination"]["evidence"] == 2 and sc9["rule_following"]["evidence"] == 1, "only the first two kinds are scored")
# skills Layer 6 doesn't score can't be opened or stepped up
for sk_, md_ in (("memory", 2), ("tool:ride_time", 2), ("personality", 2)):
    try:
        sk.set_mode(c9, sk_, md_, door="app_button")
        ok(False, "refused")
    except sk.SkillError as e:
        ok(e.code == "not_earned", "%s can't be earned: Layer 6 doesn't score it" % sk_)
# no gate from satisfaction
ok(not hasattr(sk, "SAT_STEP") and "satisfaction_line" not in sk.view(c9), "no satisfaction line on opening a skill")
# the fade is adjustable
c9.execute("delete from skill_evidence")
sk._add(c9, NOW - 30 * DAY, "conversation", "dream", "old", "miss", 1.0, "inaccurate")
slow = sk.compute(c9, NOW, half_life_days=300)["scores"]["hallucination"]["misses"]
fast = sk.compute(c9, NOW, half_life_days=3)["scores"]["hallucination"]["misses"]
ok(slow > 0.8 and fast < 0.01, "the fade days setting changes how long an old miss counts")
# 10. One outcome per real attempt, including decisions made outside the call log.
import rivia_connectors as connectors  # noqa: E402
import rivia_connector_settings as settings  # noqa: E402
c9.execute("delete from skill_evidence")
c9.execute("delete from skill_attempts")
core = tools.open_db()
core.executescript(connectors.PENDING_SCHEMA)
core.execute("delete from calls")
base = int(NOW) - 11000
grades = []
today = memory.today_open()
for i, (code, grade, response) in enumerate((
        (None, "yes", None), (None, "no", None), (None, "yes", "No, not that"),
        (None, "yes", "Undo that"), ("bad_args", None, None), ("network", None, None),
        ("needs_confirm", None, None), ("confirmed", "yes", None), ("declined", None, None),
        (None, "unsure", None), (None, "yes", None))):
    t = base + i * 1000
    if code in ("confirmed", "declined"):
        pid = connectors.create_pending("test", "ride_time", {}, "test", now=t-1)
        core.execute("update connector_pending set state=?, decided_at=? where id=?", (code, t, pid))
        if code == "confirmed":
            core.execute("insert into calls values(?,?,?,?,?,?,?)",
                         (iso(t), "app", "ride_time", "confirmed.ride_time", 1, None, 1))
    else:
        core.execute("insert into calls values(?,?,?,?,?,?,?)",
                     (iso(t), "app", "ride_time", "test", int(code in (None, "needs_confirm")), code, 1))
    if grade:
        grades.append(dict(at=t+1, tool="ride_time", right=grade))
    if response:
        memory.add_event(today, "message", response, at=t+3, now=NOW)
core.commit()
core.close()
today.close()
mem = memory.memory_open()
rid = mem.execute("insert into dream_reports(night,mode,status,model,lines,counts,started_at) "
                  "values('2026-12-06','shadow','ok','test','[]','{}',?)", (NOW-500,)).lastrowid
mem.execute("insert into dream_shadow values(?,?)", (rid, json.dumps({"tool_grades": grades})))
mem.commit()
mem.close()
sk._accuracy(c9, NOW-DAY, NOW-401)
def outcomes():
    return [r[0] for r in c9.execute("select why from skill_evidence where source='accuracy' order by at")]
ok(outcomes() == ["verified", "dream found false", "corrected", "undone", "bad_args", "verified", "declined"],
   "confirmed and direct calls need truth, no double credit, corrections, undo, declines and bad args win")
sk._accuracy(c9, NOW-DAY, NOW)
sk._accuracy(c9, NOW-DAY, NOW)
ok(len(outcomes()) == 8 and outcomes()[-1] == "verified", "ten minute wait, replay safe")

own = ["bad_request", "bad_value", "bad_check", "unknown_connector", "not_found"]
external = ["network", "calendar_http", "gmail_http", "maps_http", "timeout"]
core = tools.open_db()
core.execute("delete from calls")
for i, code in enumerate(own + external):
    core.execute("insert into calls values(?,?,?,?,?,?,?)",
                 (iso(base + i), "app", "ride_time", "test", 0, code, 1))
ok(sorted(code for ref, _, _, code in sk._attempts(core, NOW-DAY) if ref.startswith("call:")) == sorted(own),
   "only argument and invented ID errors count")
core.close()

c9.execute("delete from skill_attempts")
c9.execute("delete from skill_evidence")
turns, grades, replies = {}, {}, {}
for i, right in enumerate(("yes", "yes", "unsure", None)):
    t = base + 1000 * i
    c9.execute("insert into skill_attempts(ref,tool,at) values(?,'ride_time',?)", (str(i), t))
    turns[t + .1] = "undone" if i == 0 else "corrected" if i == 1 else None
    turns[t + 3] = "corrected" if i == 0 else None
    if right:
        grades["ride_time", t + .6] = right
    replies[t + 2] = "yes" if i < 2 else "no"
sk._grade_attempts(c9, NOW, turns, grades, replies)
ok(outcomes() == ["corrected", "verified", "dream found false", "dream found false"],
   "T.100 prompt precedes T.600 call logged at T.000, later correction and false replies count")

# A clean call stays pending without a dream. A false reply defeats a positive tool grade.
c9.execute("delete from skill_attempts")
c9.execute("delete from skill_evidence")
c9.executemany("insert into skill_attempts(ref, tool, at) values(?, 'ride_time', ?)",
               [("one", base), ("two", base + 100), ("three", base + 1000)])
sk._grade_attempts(c9, NOW, {base + 10: None, base + 110: "undone"},
                   {("ride_time", base): "yes", ("ride_time", base + 100): "yes"}, {base + 1: "no"})
ok(outcomes() == ["dream found false", "undone"], "one undo, false claim, ungraded call pending")
sk._grade_attempts(c9, NOW, {base + 1010: None, base + 1020: "corrected"},
                   {("ride_time", base + 1000): "yes"}, {})
ok(outcomes()[-1] == "verified", "a correction two turns later is not attributed to the call")

# 11. Exercise the production score set, the screen, the actual settings file and her read-only view.
c9.execute("delete from skill_evidence")
for s in sk.SCORED:
    sk._add(c9, NOW, s, "dream", "trust", "hit", 200)
for i in range(3):
    sk._add(c9, NOW, "tool:ride_time", "accuracy", i, "hit", 1)
ok(not sk.view(c9, NOW)["offers"], "3/3 on the actual screen earns nothing")
for i in range(3, 100):
    sk._add(c9, NOW, "tool:ride_time", "accuracy", i, "hit" if i < 98 else "miss", 1)
ok(next(t for t in reg.my_tools()["tools"] if t["name"] == "ride_time")["offer"], "waiting in my_tools")
os.environ["RIVIA_TRUST_KILL"] = "1"
try:
    ok(not sk.view(c9, NOW)["offers"] and
       tapp.handle_skill({"skill": "tool:ride_time", "mode": 2}, c9, NOW)[0] == 403,
       "the kill switch blocks an offer even if the screen was already open")
finally:
    del os.environ["RIVIA_TRUST_KILL"]
ok(tapp.handle_skill({"skill": "tool:ride_time", "mode": 3}, c9, NOW)[0] == 403, "no jumping to 3")
for mode in (2, 3):
    if mode == 3:
        for s in sk.SCORED:
            for weight, expected in ((69, False), (70, True)):
                c9.execute("update skill_evidence set weight=? where skill=? and ref='trust'", (weight, s))
                offered = any(o["tool"] == "ride_time" for o in sk.view(c9, NOW)["offers"])
                ok(offered == expected, "%s must reach .90 for mode 3" % s)
            c9.execute("update skill_evidence set weight=200 where skill=? and ref='trust'", (s,))
    ok(tapp.handle_skill({"skill": "tool:ride_time", "mode": mode}, c9, NOW)[0] == 200,
       "one switch per step")
ok(not next(t for t in reg.my_tools()["tools"] if t["name"] == "ride_time")["offer"], "offer consumed")
cal = "calendar_add_event"
entry = reg.ToolEntry(name=cal, description="test", label="Calendar", switch=None, kind="acts",
                      time_budget_s=5, fn=lambda: None, source="connector:calendar",
                      gate=lambda: settings.is_unlocked("calendar", cal))
reg.REGISTRY.append(entry)
# The real installed calendar connector isn't loaded in this suite; say where it is installed (T155 round 3 ties the
# reviewed list to the installed folder).
connectors._CONNECTOR_FOLDERS["calendar"] = os.path.join(str(_paths.CODE), "connectors", "calendar")
delete_entry = reg.ToolEntry(name="calendar_delete_event", description="test", label="Delete", switch=None,
                             kind="acts", time_budget_s=5, fn=lambda: None, source="connector:calendar", gate=lambda: False)
reg.REGISTRY.append(delete_entry)
try:
    body = {"skill": "tool:" + cal, "mode": 1}
    for s in sk.SCORED:
        c9.execute("update skill_evidence set weight=21 where skill=? and ref='trust'", (s,))
        ok(not any(o["tool"] == cal for o in sk.view(c9, NOW)["offers"])
           and tapp.handle_skill(body, c9, NOW)[0] == 403, "%s below .75 blocks unlock" % s)
        c9.execute("update skill_evidence set weight=200 where skill=? and ref='trust'", (s,))
    delete_row = next(r for r in sk.view(c9, NOW)["state"]["skills"] if r["skill"] == "tool:calendar_delete_event")
    ok(delete_row["mode"] == 0 and delete_row["next_mode"] is None and delete_row["hard_limit"],
       "locked calendar delete never offered")
    offer = next(o for o in tapp.view(c9, NOW)["skills"]["offers"] if o["tool"] == cal)
    ok(offer["mode"] == 1 and offer["unlock"] and cal not in reg.listed_names(), "offer leaves lock closed")
    body["note"] = "x" * 201
    ok(tapp.handle_skill(dict(body, mode=2), c9, NOW)[0] == 403 and cal not in reg.listed_names(),
       "cannot bypass the lock")
    ok(tapp.handle_skill(body, c9, NOW)[0] == 200 and cal in reg.listed_names() and connectors._tool_mode(cal) == 1,
       "Jordan accepts and calendar asks first")
    ok(c9.execute("select note from skill_modes where skill=?", (body["skill"],)).fetchone()[0] == "x" * 200,
       "unlock note truncated")
    settings.set_unlocked("calendar", cal, False, door="app_button", note="test", now=NOW)
    sk._add(c9, NOW, body["skill"], "accuracy", "bad", "miss", 1)
    ok(not any(o["tool"] == cal for o in sk.view(c9, NOW)["offers"])
       and tapp.handle_skill(body, c9, NOW)[0] == 403, "one miss prevents bootstrap after re-lock")
    for i in range(30):
        sk._add(c9, NOW, body["skill"], "accuracy", i, "hit", 1)
    ok(any(o["tool"] == cal for o in sk.view(c9, NOW)["offers"]), "Wilson accuracy earns re-unlock")
    ok(tapp.handle_skill(dict(body, right=100), c9, NOW)[0] == 400, "no evidence in the POST")
    ok(not any("evidence" in r.path for r in tapp.routes()) and
       not any(t.fn in (sk._add, sk.set_mode, sk._accuracy) for t in reg.all_entries()), "no write tool or evidence route")
finally:
    reg.REGISTRY.remove(delete_entry)
    reg.REGISTRY.remove(entry)
c9.close()

# 8. never a tool
for m in ("rivia_tools.py", "rivia_server.py"):
    tree = ast.parse(open(_paths.src(m)).read())
    names = {a.name for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom)) for a in n.names}
    ok("rivia_skills" not in names, "%s doesn't import the skill tree" % m)

print("test_skills: %d checks passed" % COUNT["n"])
