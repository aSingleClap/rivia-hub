# rivia_progress.py: Step 5 (Progress Trend) in one piece (emotion spec, Step 5.6 merge; Layers 5 and 6 redesign).
#
# Her goal is "help him well in conversation" (Jordan, Dec 4: "Keep the five and approve it"). She only reports:
# nothing here moves anything, sends anything, calls Gemini or calls a tool.
#
# What one tick does (the collector calls shadow_tick() right after 4.9's dials):
#   1. Turn each chat day into one gap number (5.1, 5.2): misses as a share of all the day's weighted signals in the
#      skill tree's evidence (his thumbs, corrections, thanks, cursing at her, the dream's grades, her tools).
#   2. Read the trend over the last 14 chat days (5.3): shrinking, growing or flat.
#   3. Turn the trend into a small mood pull and log it beside Step 4's pull (5.4), in the trend_mood table.
#
# Dec 6 (refactor piece 2, Jordan: "All of the scheduling stuff"): the old day-plan scoring is gone with scheduling.
# Counted once with Layer 4: outage_windows() finds the stretches the server was down or the tunnel unreachable
# from Step 4's own readings; the skill tree uses them so a tool failing during an outage is never her miss.
#
# What it never does: open emotion.db (5.4 refuses it too), open a sign-in file, ~/.rivia or auth.db, call Gemini
# or the network, or write anywhere but the body.db connection it is handed.
#
# Goals (5.5): no code here runs a goal yet. Scheduling is gone (Dec 6), so there are no plan runs to limit, and the
# tool loop doesn't report its use yet. start_goal(), save_goal() and log_goal() are the storage 5.5 asked 5.6 for,
# ready for when it does. A goal's limits come from the app (5.7); RIVIA_GOAL_COST_USD can add a money cap on top.
import json
import os
import sys
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import rivia_goal_limits as goals
import rivia_progress_settings as psettings
import rivia_trend as trendmod
import rivia_trend_mood as mood

TZ = ZoneInfo("America/New_York")
OUTAGE_GAP_S = 5 * 60          # no body reading for this long = the server was down (the collector reads each minute)
OUTAGE_TUNNEL_MIN = 50.0       # a reading's tunnel_unreachable at or over this = the phone couldn't get through
STANDING_GOOD_MAX = 0.20       # a flat trend sitting at or under this gap is "on track" (5.4 content); over is "off"
                               # (5.4 focused). Guess: Nov 16 to 18's real days read 0.07 to 0.20.
GOALS_KEEP_S = 30 * 86400
COST_ENV = "RIVIA_GOAL_COST_USD"

# Dec 6 (refactor piece 2): the day-plan scores went with scheduling; their table goes too.
SCHEMA = """
drop table if exists plan_days;
create table if not exists goals(
    goal_id text primary key, updated integer not null, record text not null);
create table if not exists goal_log(
    at integer not null, goal_id text not null, action text not null, row text not null);
"""


def enabled():
    """On unless RIVIA_PLAN_SHADOW is 0/false/off/no. Same switch style as RIVIA_BODY_SHADOW."""
    return os.environ.get("RIVIA_PLAN_SHADOW", "1").strip().lower() not in ("0", "false", "off", "no")


def _guard(con):
    for _, name, path in con.execute("pragma database_list").fetchall():
        if name == "main" and path and path.replace("\\", "/").rsplit("/", 1)[-1] == "emotion.db":
            raise ValueError("Step 5 shadow rows never go in emotion.db")


def _day_bounds(day_s):
    d = date.fromisoformat(day_s)
    start = datetime(d.year, d.month, d.day, tzinfo=TZ)
    return int(start.timestamp()), int((start + timedelta(days=1)).timestamp())


def _today(now):
    return datetime.fromtimestamp(now, TZ).date()


# ---------- counted once: when was the server down? ----------

def outage_windows(con, lo, hi, now):
    """(start, end) stretches between lo and hi when the server was down or unreachable, from 4.2's reads table.
    Returns None when the readings don't cover lo..hi (nothing is known, so nothing should be left out)."""
    try:
        rows = con.execute("select at, signals from reads where at between ? and ? order by at",
                           (lo - OUTAGE_GAP_S, hi + OUTAGE_GAP_S)).fetchall()
        first = con.execute("select min(at) from reads").fetchone()[0]
    except Exception:  # noqa: BLE001  (no reads table yet)
        return None
    end = min(hi, now)
    if first is None or first > lo or not rows:
        return None
    out = []
    prev = None
    for at, sig in rows:
        if prev is not None and at - prev > OUTAGE_GAP_S:
            out.append((prev, at))
        try:
            tun = json.loads(sig or "{}").get("tunnel_unreachable")
        except (TypeError, ValueError):
            tun = None
        if isinstance(tun, (int, float)) and not isinstance(tun, bool) and tun >= OUTAGE_TUNNEL_MIN:
            out.append((at - 60, at))
        prev = at
    if prev is not None and end - prev > OUTAGE_GAP_S:
        out.append((prev, end))  # down since the last reading
    out = sorted((max(lo, s), min(hi, e)) for s, e in out if e > lo and s < hi)
    merged = []
    for s, e in out:
        if merged and s <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))
    return merged


# ---------- Layers 5 and 6 redesign (Jordan, Dec 4: "Keep the five and approve it") ----------
# Her goal is "help him well in conversation". The trend reads conversation days: each day with chat gets a gap
# = misses / (hits + misses) from the skill tree's
# evidence (rivia_skills: his corrections, thumbs, thanks, cursing at her, the dream's grades, her tools). Only days
# with chat count, and they're laid end to end as if consecutive ("chat days", not calendar days), so a quiet week
# pauses the trend instead of thinning it.
CHAT_DAYS_USED = 14
CHAT_DAYS_MIN = 5


def conversation_gaps(con, now):
    """(pseudo-day, gap) for the last CHAT_DAYS_USED days with chat before today, oldest first, laid on consecutive
    dates ending yesterday. [] until CHAT_DAYS_MIN such days exist. Reads only."""
    today = _today(now)
    try:
        rows = con.execute("select day, kind, sum(weight) from skill_evidence "
                           "where source != 'accuracy' and day < ? group by day, kind",
                           (today.isoformat(),)).fetchall()
    except Exception:  # noqa: BLE001  (no skill tree yet)
        return []
    per = {}
    for d, kind, w in rows:
        per.setdefault(d, {"hit": 0.0, "miss": 0.0})[kind] += float(w or 0)
    days = [d for d in sorted(per) if per[d]["hit"] + per[d]["miss"] > 0][-CHAT_DAYS_USED:]
    if len(days) < CHAT_DAYS_MIN:
        return []
    out = []
    for i, d in enumerate(days):
        pseudo = (today - timedelta(days=len(days) - i)).isoformat()
        out.append((pseudo, round(per[d]["miss"] / (per[d]["hit"] + per[d]["miss"]), 4)))
    return out


def goal_gaps(con, now):
    """The gaps the trend reads, and which goal they came from: chat days (the day-plan goal went with scheduling)."""
    return conversation_gaps(con, now), "conversation"


# ---------- 5.3 -> 5.4: names lined up ----------

def steadiness(tr):
    """How steady a flat week is, 0..1, for 5.4. 5.3 gives flat a strength of 0, but 5.4 reads a flat reading's
    strength as "how steady", so a flat week would never show as content or focused. Merge rule: level (slope inside
    5.3's flat band) counts fully, sliding to 0 at the band's edge, so a week that is flat only because the days zigzag
    too much to call is not "steady". Fewer than a full week of scored days counts for less."""
    spw = tr.get("slope_per_week")
    if spw is None:
        return 0.0
    level = max(0.0, 1.0 - abs(spw) / trendmod.FLAT_BAND)
    days = min(1.0, len(tr.get("days_used") or ()) / float(trendmod.SPAN_DAYS))
    return round(level * days, 3)


def reading_for_mood(tr, now, on_track=STANDING_GOOD_MAX):
    """5.3's trend() result in the shape 5.4 reads. 5.3 says `level` (where the gap sits); 5.4 wants `standing`.
    For flat, 5.4's strength is how steady the week was (see steadiness)."""
    level = tr.get("level")
    standing, strength = None, tr["strength"]
    if tr["direction"] == "flat" and level is not None:
        standing = "good" if level <= on_track else "bad"
        strength = steadiness(tr)
    return {"direction": tr["direction"], "strength": strength, "standing": standing, "at": int(now)}


def shadow_tick(con, now, body_share=(0.0, 0.0, 0.0)):
    """One Step 5 shadow reading at `now` (epoch seconds), in the body.db connection the collector holds.
    body_share is 4.9's dials row "share" from the same tick. Returns a summary dict. Changes nothing about her."""
    _guard(con)
    now = int(now)
    con.executescript(SCHEMA)
    # 5.7: Jordan's edits from the app, read once a tick. A broken edit file means the code's values (and a note).
    eff = psettings.effective()
    vals = eff["values"]
    series, goal = goal_gaps(con, now)
    tr = trendmod.trend(series, today=_today(now))
    rd = reading_for_mood(tr, now, psettings.on_track_line(vals))
    row = mood.shadow_tick(con, now, rd, body_share=body_share, tune=psettings.mood_tune(vals))
    # Dec 4 (Jordan: "Yes go ahead with all of it"): Layer 5 live. Her mood follows the trend's stepped, trimmed
    # share when switch 5.8 is on (quiet until there's a trend: 5 chat days).
    try:
        import rivia_live as live
        if isinstance(row, dict) and row.get("share") is not None:
            live.trend_tick(tuple(row["share"]), now, note="trend: %s" % row.get("cause"))
    except Exception as e:  # noqa: BLE001  (a live write failing never stops the trend's own log)
        print("rivia: trend write skipped (%s)" % type(e).__name__, file=sys.stderr)
    return {"at": now, "trend": tr, "mood": row, "goal": goal,
            "settings": {"edited": eff["changed"], "problems": eff["problems"]}}


def recent_days(con, limit=14):
    """The newest chat days, newest first, for `rivia body plan` and the review: each day's gap and its weighted
    hits and misses from the skill tree's evidence. Read-only."""
    try:
        rows = con.execute("select day, kind, sum(weight) from skill_evidence "
                           "where source != 'accuracy' group by day, kind").fetchall()
    except Exception:  # noqa: BLE001  (no skill tree yet)
        return []
    per = {}
    for d, kind, w in rows:
        per.setdefault(d, {"hit": 0.0, "miss": 0.0})[kind] += float(w or 0)
    out = []
    for d in sorted(per, reverse=True)[:int(limit)]:
        h, m = per[d]["hit"], per[d]["miss"]
        if h + m > 0:
            out.append({"day": d, "gap": round(m / (h + m), 4), "hits": round(h, 2), "misses": round(m, 2)})
    return out


# ---------- 5.5: where goal records live (not called by anything yet) ----------

def cost_cap():
    """Jordan's money cap per goal from RIVIA_GOAL_COST_USD, or None (the default: no money cap). Kept to 5.5's
    hard ceiling. A bad value means no cap and is reported, never guessed."""
    raw = os.environ.get(COST_ENV, "").strip()
    if not raw:
        return None
    try:
        v = float(raw)
    except ValueError:
        return None
    if not v > 0 or v != v:
        return None
    return min(v, goals.HARD_CEILING["cost_usd"])


def _tighter(a, b):
    """The tighter of two limits; None means no limit."""
    if a is None:
        return b
    if b is None:
        return a
    return min(a, b)


def start_goal(con, goal_id, kind, *, instruction, stop_when, now, limits=None, from_jordan=False):
    """5.5's new_goal() with the limits Jordan set in the app (5.7), saved in body.db.
    - A kind Jordan switched off in the app is refused, and his lower try count is kept on the goal.
    - The goal's limits start from the app's values for its kind (the code's, where he changed nothing). Those come
      only from his app button, so they may be looser than the code's defaults; nothing passes 5.5's hard ceiling.
    - limits= from the caller can only make them tighter, unless from_jordan is True (his own message).
    - RIVIA_GOAL_COST_USD, if set, is a money cap on every goal; the tighter of it and the app's cap wins."""
    _guard(con)
    tries = None
    base = None
    if kind in goals.DEFAULT_LIMITS:  # unknown kinds go on to 5.5's own refusal
        on, tries = psettings.goal_switch_and_tries(kind)
        if not on:
            raise goals.GoalError("goal_off", "%s goals are switched off in the app" % kind)
        if tries >= goals.caution.BASE_MAX_ATTEMPTS:
            tries = None  # Jordan's count equals 4.7's: leave 4.7's rule to decide alone, exactly as before 5.7
        base = psettings.goal_limits(kind)
        cap = cost_cap()
        if cap is not None:
            base["cost_usd"] = _tighter(base["cost_usd"], cap)
        if limits is not None:
            if not isinstance(limits, dict) or not set(limits) <= set(goals.CAP_KEYS):
                raise goals.GoalError("bad_value", "limits may only name %s" % ", ".join(goals.CAP_KEYS))
            for k, v in limits.items():
                base[k] = v if from_jordan else _tighter(base[k], v)
        limits, from_jordan = base, True  # every looser value here came from Jordan (app button or his message)
    g = goals.new_goal(goal_id, kind, instruction=instruction, stop_when=stop_when, now=now,
                       limits=limits, from_jordan=from_jordan, max_tries=tries)
    save_goal(con, g, now)
    return g


def save_goal(con, goal, now):
    _guard(con)
    con.executescript(SCHEMA)
    con.execute("insert or replace into goals values(?,?,?)", (goal["goal_id"], int(now), json.dumps(goal)))
    con.execute("delete from goals where updated < ?", (int(now) - GOALS_KEEP_S,))


def load_goal(con, goal_id):
    con.executescript(SCHEMA)
    r = con.execute("select record from goals where goal_id = ?", (goal_id,)).fetchone()
    return json.loads(r[0]) if r else None


def log_goal(con, goal, decision, now):
    """5.5's log_row(), stored in goal_log (a month)."""
    _guard(con)
    con.executescript(SCHEMA)
    row = goals.log_row(goal, decision, now=now)
    con.execute("insert into goal_log values(?,?,?,?)", (int(now), goal["goal_id"], decision["action"],
                                                         json.dumps(row)))
    con.execute("delete from goal_log where at < ?", (int(now) - GOALS_KEEP_S,))
    return row


if __name__ == "__main__":  # on the tablet: python rivia_progress.py  (shows the last 7 scored days, read-only)
    import rivia_normal as normal
    c = normal.db_open()
    try:
        print(json.dumps(recent_days(c, 7), indent=2))
    finally:
        c.close()
