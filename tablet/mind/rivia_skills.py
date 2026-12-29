# rivia_skills.py: Layer 6 as a skill tree (Layers 5 and 6 redesign, approved by Jordan Dec 4: "Keep the five and
# approve it"). Spec: Claude Doc 41618317-396b-4ac3-998e-85d792f5b366.
#
# Trust stops being one number with three unlocks. Every thing she can do is a skill with its own level, earned from
# evidence of how well she does it:
#   - core skills (hers with every tool taken away): conversation, instructions, personality, memory, reading
#   - tool skills: one per tool she can call ("tool:<name>")
# Each tool skill has a mode Jordan sets by hand (1 when told or asks first, 2 does it and says so, 3 does it quietly).
# A skill whose score falls 0.10 under the line that earned its mode drops back one mode on its own. Hard limits
# never leave mode 1.
#
# Dec 7 (refactor piece 3e, D3 follow-up, Jordan: l6.score scores only how much she hallucinates and how well she
# follows her prompts and rules): every source below is still COLLECTED into skill_evidence (Layer 5 reads all of it
# for its daily gap), but only two skills are SCORED: "conversation" (is what she says true: the dream's accuracy
# grade, his words about a wrong or made-up answer, the Flash read's corrections) and "instructions" (does she follow
# her prompts and rules: the dream's on-instruction grade, his words about a forgotten or ignored rule). Thumbs,
# praise, thanks, tool results, style reactions and pattern answers are not scored: no satisfaction number, no tool,
# personality, memory or reading skill, and no satisfaction gate on opening a skill (SCORED below). In the table
# below, a words correction is split by kind in _from_feedback: wrong or made up -> conversation, forgot or ignored a
# rule -> instructions, any other complaint -> conversation but not scored.
#
# Phase 2c: only adjudicated attempts count for tool modes. Raw signals still feed Layer 5.
# A verified attempt counts once at full weight regardless of age. The trust pair above keeps its own scoring.
#
# Evidence (one row per signal, re-read idempotently from what the tablet already logs; back-fills 14 days):
#   source        from                                   skill / weight
#   thumb         trust_feedback thumbs (her reply)      satisfaction hit/miss 1.0
#   words         trust_feedback words (his message)     praise: satisfaction hit 1.0; correction: conversation miss 1.0
#   flash         appraisal_events (Step 3, per message) thanked: satisfaction hit 0.75; corrected: conversation miss
#                                                        0.75; cursed_at_her: satisfaction miss 0.75. A message whose
#                                                        words copy already counted isn't counted again.
#   dream         memory.db dream answers (M3 shadow on) each graded reply: accurate yes/no -> conversation hit 0.25 /
#                                                        miss 0.75; on-instruction -> instructions; both yes ->
#                                                        satisfaction quiet hit 0.25. Each graded tool use -> its tool.
#   tool          core.db calls (her tools)              worked: hit 0.5; failed on her side: miss 0.5; failed during an
#                                                        outage (Step 5's windows) or on his input: nothing
#   style         style_messages reaction (Layer 8)      after a styled reply: plays along hit 0.5, knock it off miss 0.5
#   pattern       reading_patterns decided by Jordan     confirmed: reading hit 1.0; rejected: reading miss 1.0
#   memory        (after M5: memories he confirms or corrects, 1.5)
#
# Never an MCP tool. She never writes any of this; only code and Jordan's app button do.
from bisect import bisect_right
import hashlib
import json
import math
import os
import re
import sqlite3
import sys
import time
from zoneinfo import ZoneInfo
from datetime import datetime

TZ = ZoneInfo("America/New_York")   # Jordan's day


CORE = {
    "conversation": ("Conversation accuracy", "Is what she says true and right?"),
    "instructions": ("Following instructions", "Does she stay in character and follow her mood and style lines?"),
    "personality": ("Personality", "Does her style land with Jordan?"),
    "memory": ("Memory", "Does she remember things about Jordan correctly? (after M5)"),
    "reading": ("Reading Jordan", "Does she read his state right?"),
}
CORE_OPENS = {   # what a core skill's level 2 can open (switched on by hand, like modes)
    "conversation": "Speak up (with following instructions): follow up unprompted, point out patterns, push back",
    "instructions": "Speak up (with conversation accuracy)",
    "personality": "Layer 8 may use its stronger styles (strength 3)",
    "memory": "Bring up things she remembers without being asked (M5)",
    "reading": "Adjust to his state without checking first",
}
MODES = {1: "when told, or asks first", 2: "does it and says so", 3: "does it quietly"}
LEVELS = {2: 0.75, 3: 0.90}
DROP = {2: 0.65, 3: 0.80}                 # a mode drops back one step under this score (0.10 under its line)
PRIOR_HIT, PRIOR_TOTAL = 2.0, 10.0        # a skill starts at 0.20: score = (hits + 2) / (hits + 1.5 misses + 10)
# What Layer 6 scores (Dec 7). None means every skill (the old behaviour, used by the tests of the machinery).
SCORED = ("conversation", "instructions")
# His words only count toward a score when they were about a wrong or made-up answer, or an ignored rule.
WORDS_SCORED = ("wrong or made up", "ignored or forgot")
MISS_COST = 1.5                           # a miss costs more than a hit earns
HALF_LIFE_DAYS = 30.0
BACKFILL_DAYS = 14
TICK_EVERY_S = 10 * 60
KEEP_DAYS = 90
STYLE_WINDOW_S = 15 * 60
# Hard limits (never past mode 1): spending money, sending messages as Jordan, deleting data. Editing her own code,
# settings, state or self-model is never a tool at all. Dec 4 preview: "setting" matched a tool for Jordan's own
# settings, which isn't editing herself, so the list names only the hard actions.
HARD_WORDS = ("delete", "remove", "send", "pay", "purchase", "buy", "spend")
DOOR = "app_button"
NOTE_MAX = 200

SCHEMA = """
create table if not exists skill_evidence(
  id integer primary key,
  at real not null, day text not null,
  skill text not null,                 -- a core skill, "tool:<name>" or "satisfaction"
  source text not null, ref text not null,
  kind text not null check (kind in ('hit','miss')),
  weight real not null, why text,
  unique(source, ref, skill)
);
create index if not exists skill_evidence_skill on skill_evidence(skill, at);
create index if not exists skill_accuracy on skill_evidence(skill,kind) where source='accuracy';
create table if not exists skill_attempts(
  ref text primary key, tool text not null, at real not null, grade text, reason text
);
create table if not exists skill_modes(
  skill text primary key, mode integer not null check (mode between 1 and 3),
  set_at real not null, door text not null, note text
);
create table if not exists skill_log(
  id integer primary key, at real not null, skill text not null, event text not null,
  from_mode integer, to_mode integer, why text
);
create table if not exists skill_state(at real primary key, row text not null);
create table if not exists skill_meta(key text primary key, value text);
"""


class SkillError(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code = code


def _log(msg):
    print("rivia skills: %s" % msg, file=sys.stderr)


def prepare(con):
    con.executescript(SCHEMA)


def _meta(con, key, value=None):
    if value is None:
        r = con.execute("select value from skill_meta where key = ?", (key,)).fetchone()
        return r[0] if r else None
    con.execute("insert or replace into skill_meta values(?,?)", (key, str(value)))


def _day(at):
    return datetime.fromtimestamp(at, TZ).date().isoformat()


def _add(con, at, skill, source, ref, kind, weight, why=None):
    con.execute("insert or ignore into skill_evidence(at, day, skill, source, ref, kind, weight, why) "
                "values (?,?,?,?,?,?,?,?)", (at, _day(at), skill, source, str(ref), kind, float(weight),
                                             (why or "")[:NOTE_MAX] or None))


def _table(con, name):
    return con.execute("select 1 from sqlite_master where type = 'table' and name = ?", (name,)).fetchone() is not None


def _ro(name):
    import rivia_store as store
    path = store.db_path(name)
    if not os.path.exists(path):
        return None
    return sqlite3.connect("file:%s?mode=ro" % path, uri=True, timeout=10)


# ---------- evidence ----------

def collect(con, now):
    """Reads every source since `now - BACKFILL_DAYS` and adds what's new (insert or ignore). Never raises for one
    bad source: it's skipped and logged by type. Returns {source: rows seen}."""
    since = now - BACKFILL_DAYS * 86400
    seen = {}
    for name, fn in (("words", _from_feedback), ("flash", _from_flash), ("dream", _from_dream),
                     ("tool", _from_tools), ("accuracy", _accuracy), ("style", _from_style), ("pattern", _from_patterns)):
        try:
            seen[name] = fn(con, since, now)
        except Exception as e:  # noqa: BLE001
            _log("%s evidence skipped (%s)" % (name, type(e).__name__))
            seen[name] = None
    return seen


def _from_feedback(con, since, now):
    if not _table(con, "trust_feedback"):
        return 0
    import rivia_satisfaction as sat
    n = 0
    for fid, at, source, value, mid, note in con.execute(
            "select id, at, source, value, message_id, note from trust_feedback where at >= ? and source in "
            "('thumb', 'words')", (since,)):
        if source == "thumb":
            _add(con, at, "satisfaction", "thumb", "thumb:%s" % (mid or fid), "hit" if value > 0 else "miss", 1.0,
                 "thumbs %s" % ("up" if value > 0 else "down"))
        elif value > 0:
            _add(con, at, "satisfaction", "words", "words:%s" % (mid or fid), "hit", 1.0, "praise in his words")
        else:
            heard = str(note or "").replace("heard:", "", 1).strip()
            kind = sat.correction_kind(heard)
            ref = "words:%s" % (mid or fid)
            if kind == "accuracy":
                _add(con, at, "conversation", "words", ref, "miss", 1.0, "wrong or made up: %s" % heard)
            elif kind == "rules":
                _add(con, at, "instructions", "words", ref, "miss", 1.0, "ignored or forgot a rule: %s" % heard)
            else:   # some other complaint: kept for Layer 5, not scored by Layer 6
                _add(con, at, "conversation", "words", ref, "miss", 1.0, "a correction in his words")
        n += 1
    return n


def _from_flash(con, since, now):
    if not _table(con, "appraisal_events"):
        return 0
    words = set()
    if _table(con, "trust_feedback"):
        words = {r[0] for r in con.execute("select message_id from trust_feedback where source = 'words' "
                                           "and message_id is not null")}
    n = 0
    for eid, at, name, mid in con.execute("select id, at, name, message_id from appraisal_events where at >= ? "
                                          "and name in ('thanked', 'corrected', 'cursed_at_her')", (since,)):
        if mid and mid in words:
            continue   # one message, one signal: his words copy already counted it
        ref = "flash:%s:%s" % (mid or eid, name)
        if name == "thanked":
            _add(con, at, "satisfaction", "flash", ref, "hit", 0.75, "he thanked her")
        elif name == "corrected":
            _add(con, at, "conversation", "flash", ref, "miss", 0.75, "he corrected her")
        else:
            _add(con, at, "satisfaction", "flash", ref, "miss", 0.75, "he cursed at her")
        n += 1
    return n


def _from_dream(con, since, now):
    m = _ro("memory")
    if m is None:
        return 0
    try:
        if not _table(m, "dream_shadow"):
            return 0
        rows = m.execute("select r.id, r.started_at, s.result from dream_reports r join dream_shadow s "
                         "on s.report_id = r.id where r.status = 'ok' and r.started_at >= ? order by r.id",
                         (since,)).fetchall()
    finally:
        m.close()
    n = 0
    for rid, started, result in rows:
        res = json.loads(result or "{}")
        for g in res.get("reply_grades") or []:
            at = g.get("at")
            if not isinstance(at, (int, float)):
                continue
            ref = "reply:%d" % int(at * 1000)
            acc, ins = g.get("accurate"), g.get("on_instruction")
            if acc in ("yes", "no"):
                _add(con, at, "conversation", "dream", ref, "hit" if acc == "yes" else "miss",
                     0.25 if acc == "yes" else 0.75, (g.get("why") or "")[:NOTE_MAX] or "dream grade")
            if ins in ("yes", "no"):
                _add(con, at, "instructions", "dream", ref, "hit" if ins == "yes" else "miss",
                     0.25 if ins == "yes" else 0.75, (g.get("why") or "")[:NOTE_MAX] or "dream grade")
            if acc == "yes" and ins == "yes":
                _add(con, at, "satisfaction", "dream", ref, "hit", 0.25, "a quiet chat the dream graded well")
            n += 1
        active = tool_names()
        for g in res.get("tool_grades") or []:
            at, tool, ok = g.get("at"), g.get("tool"), g.get("right")
            if not isinstance(at, (int, float)) or not isinstance(tool, str) or ok not in ("yes", "no") \
                    or tool not in active:
                continue
            _add(con, at, "tool:%s" % tool[:60], "dream", "toolgrade:%d" % int(at * 1000),
                 "hit" if ok == "yes" else "miss", 0.5, (g.get("why") or "")[:NOTE_MAX] or "dream grade")
            n += 1
    return n


def _from_tools(con, since, now):
    core = _ro("core")
    if core is None:
        return 0
    try:
        rows = core.execute("select ts, tool, action, ok, code from calls where door = 'app' and tool not like 'app_%' "
                            "and action not like 'agent.%' and ts >= ?",
                            (datetime.fromtimestamp(since).astimezone().isoformat(),)).fetchall()
    finally:
        core.close()
    try:
        import rivia_body_signals as sig
        body_codes = sig.BODY_CODES
    except Exception:  # noqa: BLE001
        body_codes = frozenset({"internal"})
    windows = None
    try:
        import rivia_progress as progress
        windows = progress.outage_windows(con, since, now, now)
    except Exception:  # noqa: BLE001
        windows = None
    active = tool_names()
    n = 0
    for ts, tool, action, ok, code in rows:
        if tool not in active:
            continue   # not one of her active tools (parked tools, app routes, tests)
        try:
            at = datetime.fromisoformat(ts).timestamp()
        except (TypeError, ValueError):
            continue
        ref = "call:%s:%s" % (ts, tool)
        if ok:
            _add(con, at, "tool:%s" % tool, "tool", ref, "hit", 0.5, "worked")
        elif (code or "internal") in body_codes:
            if windows and any(a <= at <= b for a, b in windows):
                continue   # an outage isn't her miss (counted once, in Layer 4)
            _add(con, at, "tool:%s" % tool, "tool", ref, "miss", 0.5, "failed: %s" % (code or "internal"))
        n += 1
    return n


WINDOW = 600
ARG_ERRORS = {"bad_args", "bad_input", "invalid_args", "invalid_arguments", "validation_error",
              "bad_request", "bad_value", "bad_check", "unknown_connector", "not_found"}


def turn_signals(events):
    """Only the first Jordan message after a call can correct that turn."""
    import rivia_satisfaction as sat
    signals = []
    for at, kind, text in events:
        if kind != "message":
            continue
        words = " ".join(re.findall(r"\w+", (text or "").lower()))
        reason = None
        if re.match(r"^(?:please )?(?:undo|revert|take that back)\b", words):
            reason = "undone"
        elif (re.match(r"^(?:no not|not that|that s wrong|that is wrong|wrong|i meant|no i meant)\b", words)
              or sat.read_words(text, after_reply=True)[0] == -1):
            reason = "corrected"
        signals.append((at, reason))
    return signals


def _attempts(core, since):
    import rivia_connector_compat as compat
    arg_errors = ARG_ERRORS | compat.LEGACY_ARG_ERRORS
    # Confirm requests are logged as successful calls. Only the card's final disposition counts.
    for rid, ts, tool, ok, code in core.execute(
            "select rowid, ts, tool, ok, code from calls where door='app' and tool not like 'app_%' "
            "and action not like 'confirmed.%' and action not like 'agent.%'"):
        try:
            at = datetime.fromisoformat(ts).timestamp()
        except (TypeError, ValueError):
            continue
        if at < since or code in ("needs_confirm", "needs_google_permission"):
            continue
        if ok or code in arg_errors or code == "undone":
            yield "call:%s:%s" % (ts, rid), tool, at, None if ok else code
    for tbl in ("connector_pending", compat.LEGACY_PENDING_TABLE):
        if _table(core, tbl):
            cols = {row[1] for row in core.execute("pragma table_info(%s)" % tbl)}
            origin_filter = " and coalesce(origin, 'chat') != 'agent'" if "origin" in cols else ""
            for pid, tool, at, state, result in core.execute(
                    "select id, tool, decided_at, state, result_json from %s where decided_at >= ?" % tbl
                    + origin_filter, (since,)):
                code = json.loads(result or "{}").get("code")
                if state in ("confirmed", "declined", "undone") or code in arg_errors:
                    yield "card:" + pid, tool, at, None if state == "confirmed" else code or state


def _turns_and_grades(since):
    """Today's messages, plus turn boundaries and grades saved before the dream archived older messages."""
    turns, grades, replies = {}, {}, {}
    today = _ro("today")
    if today is not None:
        try:
            turns.update(turn_signals(today.execute(
                "select at, kind, text from events where kind='message' and at >= ?", (since,))))
        finally:
            today.close()
    mem = _ro("memory")
    if mem is not None:
        try:
            if _table(mem, "dream_shadow"):
                for (raw,) in mem.execute("select s.result from dream_shadow s join dream_reports r "
                                          "on r.id=s.report_id where r.status='ok' and r.started_at >= ?", (since,)):
                    report = json.loads(raw or "{}")
                    turns.update(report.get("skill_turns", []))
                    for g in report.get("reply_grades", []):
                        if isinstance(g.get("at"), (int, float)):
                            if replies.get(g["at"]) != "no":
                                replies[g["at"]] = g.get("accurate")
                    for g in report.get("tool_grades", []):
                        if isinstance(g.get("at"), (int, float)) and g.get("right") in ("yes", "no"):
                            key = (g["tool"], g["at"])
                            if grades.get(key) != "no":
                                grades[key] = g["right"]
        finally:
            mem.close()
    return turns, grades, replies


def _accuracy(con, since, now):
    """Keep a stable attempt across call-log rotation and nightly grading. A miss always wins."""
    active = tool_names() | _locked_calendar()
    core = _ro("core")
    calls = []
    if core is not None:
        try:
            calls = [a for a in _attempts(core, since) if a[1] in active]
        finally:
            core.close()
    signals = _turns_and_grades(since)
    # body.db is normally in autocommit. Batch the replay into one atomic write.
    con.execute("savepoint accuracy")
    try:
        con.executemany("insert or ignore into skill_attempts(ref,tool,at,reason) values(?,?,?,?)", calls)
        count = _grade_attempts(con, now, *signals)
        con.execute("delete from skill_attempts where at < ?", (since,))
        return count
    except Exception:
        con.execute("rollback to accuracy")
        raise
    finally:
        con.execute("release accuracy")


def _grade_attempts(con, now, turns, grades, replies):
    messages = sorted(turns)
    undos = [t for t in messages if turns[t] == "undone"]
    reply_times = sorted(replies)
    attempts = con.execute("select ref,tool,at,reason,grade from skill_attempts order by at desc,rowid desc").fetchall()
    # A tool event is logged at execution, a reply shortly afterwards. Never reuse a grade.
    for ref, tool, at, reason, grade in attempts:
        # calls.ts drops fractional seconds. The last message through this cutoff is the prompt.
        cutoff = at + 1.0
        i = bisect_right(undos, cutoff)
        if i < len(undos) and undos[i] <= at + WINDOW and reason not in ARG_ERRORS | {"declined"}:
            # An unqualified undo refers to the most recent completed call, not every call in the window.
            undos.pop(i)
            reason = reason or "undone"
        i = bisect_right(messages, cutoff)
        end = messages[i] if i < len(messages) else at + WINDOW
        if end <= at + WINDOW and turns.get(end) == "corrected":
            reason = reason or "corrected"
        end = min(end, at + WINDOW)
        match = min((k for k in grades if k[0] == tool and at - 1 <= k[1] <= end),
                    key=lambda k: abs(k[1] - at), default=None)
        if match:
            grade = grades.pop(match)
        j = bisect_right(reply_times, max(at, messages[i - 1]) if i else at)
        if j < len(reply_times) and reply_times[j] <= end and replies[reply_times[j]] == "no":
            grade = "no"
        elif match and grade != "no":
            if match[1] in replies:
                grade = replies[match[1]]
            elif j < len(reply_times) and reply_times[j] <= end:
                grade = replies[reply_times[j]]
        if grade == "no":
            reason = reason or "dream found false"
        con.execute("update skill_attempts set grade=?, reason=? where ref=? and (grade is not ? or reason is not ?)",
                    (grade, reason, ref, grade, reason))
        if reason or (grade == "yes" and now >= at + WINDOW):
            skill = "tool:" + tool
            _add(con, at, skill, "accuracy", ref, "miss" if reason else "hit", 1, reason or "verified")
            if reason:
                con.execute("update skill_evidence set kind='miss',why=? where source='accuracy' "
                            "and skill=? and ref=? and kind='hit'", (reason, skill, ref))
    return len(attempts)


def _from_style(con, since, now):
    if not (_table(con, "style_messages") and _table(con, "style_log")):
        return 0
    n = 0
    for mid, at, reaction in con.execute("select message_id, at, reaction from style_messages where at >= ? and "
                                         "reaction in ('plays_along', 'knock_it_off')", (since,)):
        styled = con.execute("select 1 from style_log where kind = 'line' and styled = 1 and at < ? and at >= ? "
                             "limit 1", (at, at - STYLE_WINDOW_S)).fetchone()
        if not styled:
            continue   # a reaction counts only to a reply that really was styled (8.10 on)
        _add(con, at, "personality", "style", "style:%s" % mid, "hit" if reaction == "plays_along" else "miss", 0.5,
             "played along with her style" if reaction == "plays_along" else "told her to knock it off")
        n += 1
    return n


def _from_patterns(con, since, now):
    if not _table(con, "reading_patterns"):
        return 0
    n = 0
    for pid, state, at in con.execute("select id, state, decided_at from reading_patterns where decided_by = ? and "
                                      "decided_at >= ? and state in ('confirmed', 'rejected')", (DOOR, since)):
        _add(con, at, "reading", "pattern", "pattern:%s" % pid, "hit" if state == "confirmed" else "miss", 1.0,
             "he %s a pattern she read" % state)
        n += 1
    return n


# ---------- scores, levels, modes ----------

def _fade(age_s, half_life_days=HALF_LIFE_DAYS):
    return 0.5 ** (max(0.0, age_s) / (half_life_days * 86400))


def score_rows(rows, now, prior_hit=PRIOR_HIT, prior_total=PRIOR_TOTAL, half_life_days=HALF_LIFE_DAYS):
    """rows: (at, kind, weight). Returns (score, hits, misses), with fading and the miss cost."""
    h = sum(w * _fade(now - at, half_life_days) for at, k, w in rows if k == "hit")
    m = sum(w * _fade(now - at, half_life_days) for at, k, w in rows if k == "miss")
    return (h + prior_hit) / (h + MISS_COST * m + prior_total), h, m


def level_of(score):
    return max((level for level, line in LEVELS.items() if score >= line), default=1)


def wilson(right, wrong):
    """Lower endpoint of the two-sided 90% Wilson score interval."""
    n = right + wrong
    if not n:
        return 0.0
    z = 1.6448536269514722
    p = right / n
    return (right + z*z / 2 - z * math.sqrt(n*p*(1-p) + z*z / 4)) / (n + z*z)


def hard(skill):
    name = skill.split(":", 1)[-1].lower()
    import rivia_trust as trust
    if not skill.startswith("tool:"):
        return False
    if name in trust.HARD_LIMITS or any(w in name for w in HARD_WORDS):   # the first filter (words)
        return True
    return _unreviewed_acting_connector_tool(skill, name, trust)   # the structure (T155 round 2)


def _unreviewed_acting_connector_tool(skill, name, trust):
    """True for an acting connector tool that is not reviewed: hard, whatever it is called. Reviewed means: listed in
    trust.REVIEWED_ACTING_TOOLS under the connector that owns it AND that connector is the one installed in the
    connectors folder under that exact name. Fails closed: if the lookup raises, the answer is True."""
    try:
        import rivia_connectors as connectors
        import rivia_registry as registry
        entry = registry.entry_by_name(name)
        if entry is None or entry.kind != "acts":
            return False
        if not (isinstance(entry.source, str) and entry.source.startswith("connector:")):
            return False
        owner = entry.source.split(":", 1)[1]
        reviewed = trust.REVIEWED_ACTING_TOOLS.get(owner, ())
        return not (name in reviewed and connectors.is_installed_connector(owner))
    except Exception:  # noqa: BLE001
        return True


# Refactor piece 9: one-time migration from the five old Rivia-door tool skills to the three new ones.
TOOL_SKILL_MIGRATION = {
    "tool:get_tablet_battery": "tool:check_myself",
    "tool:hub_status": "tool:check_myself",
    "tool:health_status": "tool:check_myself",
    "tool:list_tools": "tool:my_tools",
    "tool:list_calls": "tool:my_recent_tool_use",
}
TOOL_MIGRATION_META_KEY = "migrated_rivia_door_tools_v1"


def migrate_tool_skills(con, now=None):
    """One-time migration of the five old Rivia-door tool skills to the three new ones.
    Re-keys skill_evidence (keeping all history) and skill_modes (keeping the most cautious mode
    when multiple old skills map to one new skill). Recorded in skill_meta so it runs once."""
    if not (_table(con, "skill_meta") and _table(con, "skill_evidence") and _table(con, "skill_modes")):
        return False
    if _meta(con, TOOL_MIGRATION_META_KEY):
        return False
    for old_skill, new_skill in TOOL_SKILL_MIGRATION.items():
        rows = con.execute(
            "select id, source, ref from skill_evidence where skill = ? order by id",
            (old_skill,),
        ).fetchall()
        old_short = old_skill.split(":", 1)[-1]
        for row_id, src, ref in rows:
            clash = con.execute(
                "select 1 from skill_evidence where source = ? and ref = ? and skill = ?",
                (src, ref, new_skill),
            ).fetchone()
            if clash is None:
                con.execute("update skill_evidence set skill = ? where id = ?", (new_skill, row_id))
            else:
                new_ref = "%s:from:%s" % (ref, old_short)
                if con.execute(
                    "select 1 from skill_evidence where source = ? and ref = ? and skill = ?",
                    (src, new_ref, new_skill),
                ).fetchone() is not None:
                    new_ref = "%s:from:%s:%d" % (ref, old_short, row_id)
                con.execute(
                    "update skill_evidence set skill = ?, ref = ? where id = ?",
                    (new_skill, new_ref, row_id),
                )
    by_target = {}
    for old_skill, new_skill in TOOL_SKILL_MIGRATION.items():
        by_target.setdefault(new_skill, []).append(old_skill)
    for new_skill, old_skills in by_target.items():
        candidates = [new_skill] + old_skills
        placeholders = ",".join("?" for _ in candidates)
        rows = con.execute(
            "select skill, mode, set_at, door, note from skill_modes where skill in (%s)" % placeholders,
            candidates,
        ).fetchall()
        if not rows:
            continue
        rows.sort(key=lambda r: (r[1], 0 if r[0] == new_skill else 1, -float(r[2])))
        best = rows[0]
        for old_skill in old_skills:
            con.execute("delete from skill_modes where skill = ?", (old_skill,))
        con.execute(
            "insert or replace into skill_modes(skill, mode, set_at, door, note) values (?,?,?,?,?)",
            (new_skill, best[1], best[2], best[3], best[4]),
        )
    _meta(con, TOOL_MIGRATION_META_KEY, str(time.time() if now is None else now))
    return True


def is_acting_tool(skill):
    """True when skill is a tool whose registry entry has kind == 'acts'."""
    if not isinstance(skill, str) or not skill.startswith("tool:"):
        return False
    name = skill.split(":", 1)[1]
    try:
        import rivia_registry as registry
        entry = registry.entry_by_name(name)
        return entry is not None and entry.kind == "acts"
    except Exception:  # noqa: BLE001
        return False


def tool_names():
    """Her ACTIVE tools: every tool listed right now in rivia_registry (the single source of truth)."""
    import rivia_registry as registry
    return set(registry.listed_names())


def _locked_calendar():
    import rivia_connector_settings as settings
    import rivia_registry as registry
    return {e.name for e in registry.all_entries()
            if e.source == "connector:calendar" and e.kind == "acts" and registry._switch_runs(e)
            and registry._connector_depends_unmet(e) is None and not settings.is_unlocked("calendar", e.name)}


def read_offers():
    con = _ro("body")
    if con is None:
        return set()
    try:
        return {o["skill"] for o in view(con)["offers"]}
    except sqlite3.Error:
        return set()
    finally:
        con.close()


def modes(con):
    out = {}
    for s, m, door in con.execute("select skill, mode, door from skill_modes"):
        # Acting tools start at mode 1 ("asks first") and only Jordan (app_button) can move them up.
        if hard(s) or (m > 1 and is_acting_tool(s) and door != DOOR):
            out[s] = 1
        else:
            out[s] = m
    return out


def read_modes():
    """Read-only {skill: mode} from body.db without creating it. Honors the acting-tool guard
    and folds un-migrated old tool skills in memory if the one-time migration hasn't run yet."""
    import rivia_trust as trust
    if trust.kill_state()["killed"]:
        return {}
    con = _ro("body")
    if con is None:
        return {}
    try:
        if not _table(con, "skill_modes"):
            return {}
        out = modes(con)
        migrated = _table(con, "skill_meta") and bool(_meta(con, TOOL_MIGRATION_META_KEY))
        if not migrated:
            for old_skill, new_skill in TOOL_SKILL_MIGRATION.items():
                if old_skill in out:
                    old_m = out.pop(old_skill)
                    out[new_skill] = min(out[new_skill], old_m) if new_skill in out else old_m
        return out
    except sqlite3.Error:
        return {}
    finally:
        con.close()


def counts_for_score(skill, source, why):
    """True when one evidence row is part of what Layer 6 scores (see SCORED)."""
    if SCORED is None:
        return True
    if skill not in SCORED:
        return False
    return source != "words" or str(why or "").startswith(WORDS_SCORED)


def compute(con, now, half_life_days=None, *, readonly=False, killed=False):
    """The score, level, mode and next step of each scored skill. Applies automatic drop-backs (logged). Returns the
    state row, with "scores": {"hallucination", "rule_following"} for the two things Layer 6 scores."""
    import rivia_trust as trust
    if not readonly:
        migrate_tool_skills(con, now)
    killed = killed or trust.kill_state()["killed"]
    hl = float(half_life_days) if half_life_days else HALF_LIFE_DAYS
    ev = {}
    for skill, at, kind, w, source, why in con.execute(
            "select skill, at, kind, weight, source, why from skill_evidence where skill not like 'tool:%'"):
        if not counts_for_score(skill, source, why):
            continue
        ev.setdefault(skill, []).append((at, kind, w))
    counts = {s: (h, m) for s, h, m in con.execute(
        "select skill,sum(kind='hit'),sum(kind='miss') from skill_evidence where source='accuracy' group by skill")}
    md = modes(con)
    locked = _locked_calendar()
    skills = [s for s in CORE if SCORED is None or s in SCORED]
    skills += sorted("tool:" + t for t in tool_names() | locked)
    trust_scores = {}
    offers = []
    out = []
    for s in skills:
        if s in CORE:
            sc, h, m = score_rows(ev.get(s, []), now, half_life_days=hl)
            trust_scores[s] = sc
        else:
            h, m = counts.get(s, (0, 0))
            sc = wilson(h, m)
        lvl = level_of(sc)
        row = {"skill": s, "core": s in CORE, "score": round(sc, 3), "hits": round(h, 2), "misses": round(m, 2),
               "level": lvl, "evidence": len(ev.get(s, [])) if s in CORE else h + m}
        if s in CORE:
            opened = md.get(s, 1) == 2
            if not readonly and opened and sc < DROP[2]:
                con.execute("update skill_modes set mode = 1, set_at = ?, door = 'code', note = ? where skill = ?",
                            (now, "closed: score %.2f under %.2f" % (sc, DROP[2]), s))
                con.execute("insert into skill_log(at, skill, event, from_mode, to_mode, why) values (?,?,?,?,?,?)",
                            (now, s, "dropped", 2, 1, "score %.2f fell under %.2f" % (sc, DROP[2])))
                opened = False
            row.update(name=CORE[s][0], question=CORE[s][1], opens=CORE_OPENS[s], mode=2 if opened else 1,
                       open_ready=not killed and lvl >= 2 and not opened, opened=opened)
        else:
            mode = 0 if s[5:] in locked else md.get(s, 1)
            cap = 1 if hard(s) else 3
            if not readonly and mode > 1 and sc < DROP[mode]:
                new = mode - 1
                con.execute("update skill_modes set mode = ?, set_at = ?, note = ? where skill = ?",
                            (new, now, "dropped back: score %.2f under %.2f" % (sc, DROP[mode]), s))
                con.execute("insert into skill_log(at, skill, event, from_mode, to_mode, why) values (?,?,?,?,?,?)",
                            (now, s, "dropped", mode, new, "score %.2f fell under %.2f" % (sc, DROP[mode])))
                mode = new
            # Only a first unlock can bypass the Wilson threshold.
            line = LEVELS[3] if mode == 2 else LEVELS[2]
            bootstrap = mode == 0 and h + m == 0
            ready = (not killed and cap > 1 and mode < cap and (bootstrap or sc >= line) and
                     all(trust_scores.get(k, 0) >= line for k in ("conversation", "instructions")))
            row.update(name=s[5:], mode=mode, mode_words=MODES.get(mode, "locked"), cap=cap, hard_limit=cap == 1,
                       right=h, wrong=m, lower_bound=sc,
                       next_mode=(mode + 1) if ready else None)
            if ready:
                offers.append(dict(skill=s, tool=s[5:], from_mode=mode, mode=mode + 1, right=h, wrong=m,
                                   lower_bound=sc, unlock=mode == 0))
        out.append(row)
    keys = ("score", "hits", "misses", "level", "evidence")
    by = {r["skill"]: {k: r[k] for k in keys} for r in out}
    scores = {}
    if "conversation" in by:
        scores["hallucination"] = by["conversation"]    # 1 is she never makes things up; low means she often does
    if "instructions" in by:
        scores["rule_following"] = by["instructions"]
    return {"at": now, "scores": scores, "skills": out, "offers": offers, "shadow": False}


def tick(con, now=None, force=False, killed=False, half_life_days=None):
    """Collect evidence and recompute, at most every TICK_EVERY_S. Never raises. Returns the state or None.
    killed: Layer 6's off switch (6.8) is on, so every tool skill goes back to mode 1 at once (logged)."""
    now = time.time() if now is None else now
    try:
        prepare(con)
        migrate_tool_skills(con, now)
        if killed:
            for s, m in con.execute("select skill, mode from skill_modes where mode > 1").fetchall():
                con.execute("update skill_modes set mode = 1, set_at = ?, door = 'code', note = ? where skill = ?",
                            (now, "the off switch is on", s))
                con.execute("insert into skill_log(at, skill, event, from_mode, to_mode, why) values (?,?,?,?,?,?)",
                            (now, s, "killed", m, 1, "Layer 6's off switch is on"))
        last = _meta(con, "last_tick")
        if not force and last and now - float(last) < TICK_EVERY_S:
            return None
        collect(con, now)
        active = {"tool:%s" % t for t in tool_names() | _locked_calendar()}
        for (s,) in con.execute("select distinct skill from skill_evidence where skill like 'tool:%'").fetchall():
            if s not in active:   # evidence for a tool that isn't hers (or no longer active) isn't kept
                con.execute("delete from skill_evidence where skill = ? and source != 'accuracy'", (s,))
        state = compute(con, now, half_life_days, killed=killed)
        prev = latest(con) or {}
        prev_ready = {r["skill"] for r in prev.get("skills", []) if r.get("next_mode")}
        for r in state["skills"]:
            if r.get("next_mode") and r["skill"] not in prev_ready:
                con.execute("insert into skill_log(at, skill, event, from_mode, to_mode, why) values (?,?,?,?,?,?)",
                            (now, r["skill"], "ready", r["mode"], r["next_mode"],
                             "level %d, lower bound %.3f" % (r["level"], r["score"])))
        con.execute("insert or replace into skill_state values (?,?)", (now, json.dumps(state)))
        con.execute("delete from skill_state where at < ?", (now - KEEP_DAYS * 86400,))
        con.execute("delete from skill_evidence where at < ? and source != 'accuracy'", (now - KEEP_DAYS * 86400,))
        _meta(con, "last_tick", now)
        return state
    except Exception as e:  # noqa: BLE001
        _log("tick failed (%s)" % type(e).__name__)
        return None


def latest(con):
    r = con.execute("select row from skill_state order by at desc limit 1").fetchone() if _table(con, "skill_state") \
        else None
    return json.loads(r[0]) if r else None


def set_mode(con, skill, mode, *, door, note=None, now=None):
    """Jordan's step up or down, from the app button only. Up only as far as the skill's level allows and never past
    a hard limit's cap. Core skills (Dec 4, going live): mode 2 means "opened" (its behaviour switched on), mode 1
    closed; opening needs level 2. Returns the new mode."""
    now = time.time() if now is None else now
    if door != DOOR:
        raise SkillError("wrong_door", "only Jordan's app button sets a skill's mode")
    if not isinstance(skill, str) or not (skill.startswith("tool:") or skill in CORE):
        raise SkillError("bad_value", "no such skill")
    if type(mode) is not int or mode not in ((1, 2) if skill in CORE else (1, 2, 3)):
        raise SkillError("bad_value", "core skills are 1 (closed) or 2 (opened); tools are 1, 2 or 3")
    if note is not None and not isinstance(note, str):
        raise SkillError("bad_value", "note must be text")
    prepare(con)
    migrate_tool_skills(con, now)
    state = _current(con, now)
    row = next((r for r in state["skills"] if r["skill"] == skill), None)
    if row is None and skill in CORE:
        row = {"skill": skill, "mode": (modes(con).get(skill, 1)), "level": 1}   # unscored: can only be set back to 1
    if row is None:
        raise SkillError("unknown", "no such skill")
    if mode > row.get("cap", 2):
        raise SkillError("hard_limit", "this is a hard limit: it stays at mode 1")
    old = row["mode"]
    if mode > old and not (row.get("open_ready") or row.get("next_mode") == mode):
        raise SkillError("not_earned", "this step is not available")
    note = (note or "").strip()[:NOTE_MAX] or None
    if old == 0:
        import rivia_connector_settings as settings
        try:
            settings.set_unlocked("calendar", skill[5:], True, door=door, note=note, now=now)
        except settings.ConnectorSettingsError as exc:
            raise SkillError("unlock_failed", str(exc)) from exc
    con.execute("insert or replace into skill_modes values (?,?,?,?,?)", (skill, mode, now, door, note))
    con.execute("insert into skill_log(at, skill, event, from_mode, to_mode, why) values (?,?,?,?,?,?)",
                (now, skill, "set_by_jordan", old, mode, note))
    return mode


CORE_SAYS = {   # what an opened core skill lets her do, in her instructions
    "speak_up": "You may speak up on your own: follow up on things from earlier, point out patterns you notice, and "
                "push back without being asked.",
    "personality": "You may use your stronger styles when they fit.",
    "memory": "You may bring up things you remember about him without being asked.",
    "reading": "You may adjust to how he seems without checking with him first.",
}


def for_line(con=None):
    """Layer 6 live (6.10, Dec 4): what she's been stepped up to, as plain sentences for her instructions, or "".
    Only what Jordan switched on and the skill still holds; nothing for skills at mode 1. Never raises."""
    try:
        import rivia_toggles as toggles
        if not toggles.runs("l6.live"):
            return ""
        own = con is None
        if own:
            import rivia_reading as reading
            con, own = reading._open(None)
        try:
            prepare(con)
            import rivia_perf
            # Only explicit modes above 1 can produce this sentence. With
            # none, skip scoring every tool. Never reuse a permission result.
            if rivia_perf.fast() and not con.execute("select 1 from skill_modes where mode > 1 limit 1").fetchone():
                return ""
            st = _current(con, None)
        finally:
            if own:
                con.close()
        import rivia_trust as trust
        if not st or trust.kill_state()["killed"]:
            return ""
        rows = {r["skill"]: r for r in st["skills"]}
        says = []
        if (rows.get("conversation") or {}).get("opened") and (rows.get("instructions") or {}).get("opened"):
            says.append(CORE_SAYS["speak_up"])
        for k in ("personality", "memory", "reading"):
            if (rows.get(k) or {}).get("opened"):
                says.append(CORE_SAYS[k])
        for r in st["skills"]:
            if r["core"] or r.get("mode", 1) < 2:
                continue
            if r["mode"] == 2:
                says.append("You may use %s on your own; tell him what you did." % r["name"])
            else:
                says.append("You may use %s on your own without mentioning it; it's logged." % r["name"])
        return " ".join(says)[:600]
    except Exception:  # noqa: BLE001
        return ""


def _current(con, now):
    import rivia_trust_settings as settings
    hl = settings.sat_tune(settings.effective()["values"])["half_life_days"]
    return compute(con, time.time() if now is None else now, hl, readonly=True)


def view(con, now=None):
    """What the Layer 6 card shows: the newest state plus the last 20 log lines. Reads only."""
    if not _table(con, "skill_state"):
        return {"state": None, "offers": [], "log": [], "note": "no skill reading yet"}
    log = [dict(zip(("at", "skill", "event", "from_mode", "to_mode", "why"), r)) for r in con.execute(
        "select at, skill, event, from_mode, to_mode, why from skill_log order by id desc limit 20")]
    state = _current(con, now)
    return {"state": state, "offers": state["offers"], "log": log, "modes": MODES,
            "levels": [{"level": l, "score": s} for l, s in LEVELS.items()],
            "drop": DROP}
