# rivia_live.py: Layers 4 and 5 move her real mood (Jordan, Dec 4: "Yes go ahead with all of it").
#
# Until now both only logged what they would do (Step 4.9's dials, Step 5.4's trend_mood). Live:
#   - Layer 4 (switch 4.9 Live, l4.live): each collector tick hands the dials' pulls to Step 4.6's capped tick with
#     write=True. 4.6 already holds every rule: the body moves her MOOD layer only, at most 0.25 from her baseline
#     running badly (faintly annoyed or worried, never afraid), at most 0.10 running well, no faster than 15 minutes'
#     worth per tick, nothing while a hand test is open, writes under 0.02 skipped. Door "code", cause "body".
#   - Layer 5 (switch 5.6 Live, l5.live): the trend's stepped, trimmed share (5.4) is written to her mood the same way,
#     cause "trend", with a ledger like 4.6's (each write fades with mood's half-life, so the trend keeps its share
#     by small corrections instead of piling up). Counted once with the body: 5.4's trim already keeps body + trend
#     within the body's 0.25 ceiling. Quiet until 5 chat days of evidence exist (5.3 says "not enough data").
# Both never raise into the collector; a failure is logged by type and changes nothing.
import math
import sys

TREND_CAUSE = "trend"
TREND_DOOR = "code"
TREND_LAYER = "mood"
TREND_MIN_WRITE = 0.02


def _log(msg):
    print("rivia live: %s" % msg, file=sys.stderr)


def body_on():
    try:
        import rivia_toggles as toggles
        return toggles.runs("l4.live")
    except Exception:  # noqa: BLE001
        return False


def trend_on():
    try:
        import rivia_toggles as toggles
        return toggles.runs("l5.live")
    except Exception:  # noqa: BLE001
        return False


def body_tick(stress_pull, confidence_pull, note=None):
    """Layer 4 live: one capped write of the body's pull to her mood. Returns 4.6's result or None."""
    if not body_on():
        return None
    try:
        import rivia_body_cap as cap
        return cap.tick(stress_pull, confidence_pull, write=True, note=note)
    except Exception as e:  # noqa: BLE001
        _log("body write skipped (%s)" % type(e).__name__)
        return None


def trend_share(con, now_s):
    """What is left of the trend's writes in her mood (each faded by mood's half-life). Reads only."""
    import rivia_body_cap as cap
    import rivia_emotion as emo
    import rivia_time as rt
    km = math.log(2) / emo.MOOD_HALF_LIFE_S
    total = [0.0, 0.0, 0.0]
    for at, ov, oa, od, nv, na, nd in con.execute(
            "select at, old_v, old_a, old_d, new_v, new_a, new_d from change_log where layer = ? and cause = ? "
            "order by id desc limit ?", (TREND_LAYER, TREND_CAUSE, cap.BODY_LEDGER_MAX_ROWS)).fetchall():
        age = max(0.0, now_s - rt.to_epoch(at))
        if age > 8 * emo.MOOD_HALF_LIFE_S:
            break
        k = math.exp(-km * age)
        for i, (o, n) in enumerate(((ov, nv), (oa, na), (od, nd))):
            total[i] += (n - o) * k
    return tuple(total)


def trend_tick(goal_share, now_s, note=None):
    """Layer 5 live: correct her mood so the trend's share matches goal_share (5.4's stepped, trimmed share).
    Returns {"wrote", "delta"} or None."""
    if not trend_on():
        return None
    try:
        import rivia_body_cap as cap
        import rivia_emotion as emo
        con = emo.db_open()
        try:
            cur = trend_share(con, now_s)
            delta = tuple(g - c for g, c in zip(goal_share, cur))
            if math.hypot(*delta) < TREND_MIN_WRITE:
                return {"wrote": False, "delta": delta}
            if cap._test_open(con):
                return {"wrote": False, "delta": delta, "skipped": "hand_test_open"}
            emo.nudge(*delta, cause=TREND_CAUSE, door=TREND_DOOR, note=note or "progress trend", con=con,
                      layer=TREND_LAYER)
            return {"wrote": True, "delta": delta}
        finally:
            con.close()
    except Exception as e:  # noqa: BLE001
        _log("trend write skipped (%s)" % type(e).__name__)
        return None
