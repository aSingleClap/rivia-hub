# rivia_trust_shadow.py: Step 6 in one piece, in shadow (emotion spec, Step 6: what is left of 6.3 to 6.5 and 6.8, tied together). DRAFT.
#
# The collector calls shadow_tick() every reading, right after Step 5's tick. Each tick (Dec 6: the day-plan
# predictions of 6.1 and 6.2 went with scheduling, so they and 6.3's quiet good day no longer happen; Dec 7, refactor
# piece 3b: the old 6.6 one-number trust and 6.7 unlock ladder are retired too):
#   1. 6.8: the off switch is read first. While it's on, satisfaction and confidence only count what happened after
#      it was last switched on, and every tool skill reads mode 1 (asks first).
#   2. The skill tree's tick (rivia_skills). Dec 7 (D3 follow-up, Jordan): this scores only how much she makes things up
#      and how well she follows her prompts and rules. No satisfaction number from thumbs and praise any more.
#   3. 6.4 + 6.5: confidence by area from your words correcting a made-up answer or an ignored rule; double-check
#      flags. A flag going on or off is logged with its reason.
#   4. One trust_state row when anything changed (or once an hour), kept a month, for the app card (6.9). The row
#      carries "scores" (hallucination, rule_following) and no longer "satisfaction", "trust" or "ladder" (older rows
#      on disk still do; the app card shows nothing for a missing satisfaction).
#
# Shadow only: everything goes in body.db. Nothing reaches her replies, her mood, or her tools. She never writes
# any of it (no tool imports this file; test_trust checks). RIVIA_TRUST_SHADOW=0 switches the tick off.
import json
import os
import sys

import rivia_area_confidence as aconf
import rivia_satisfaction as sat
import rivia_trust as trust
import rivia_trust_settings as tsettings

STATE_KEEP_S = 31 * 86400
STATE_EVERY_S = 3600

# Dec 6 (refactor piece 2, Jordan: "All of the scheduling stuff"): her day plans were her predictions (6.1, 6.2);
# with scheduling gone there are none, so the judged-prediction tables are dropped. Satisfaction, area confidence
# from his corrections, the off switch and the skill tree carry on.
SCHEMA = """
drop table if exists trust_predictions;
drop table if exists trust_days;
"""


def enabled():
    """On unless RIVIA_TRUST_SHADOW is 0/false/off/no. Same switch style as RIVIA_PLAN_SHADOW."""
    return os.environ.get("RIVIA_TRUST_SHADOW", "1").strip().lower() not in ("0", "false", "off", "no")


def _guard(con):
    trust._guard(con)


def _schema(con):
    con.executescript(SCHEMA)
    con.executescript(sat.SCHEMA)
    con.executescript(trust.ACTIONS_SCHEMA)


def last_state(con):
    try:
        r = con.execute("select at, row from trust_state order by at desc limit 1").fetchone()
    except Exception:  # noqa: BLE001
        return None
    return json.loads(r[1]) if r else None


def _same(a, b):
    if a is None or b is None:
        return False
    keep = lambda r: {k: v for k, v in r.items() if k not in ("at", "settings")}  # noqa: E731
    return keep(a) == keep(b)


def shadow_tick(con, now):
    """One Step 6 reading at `now` (epoch seconds) in the collector's body.db connection. Returns the state row.
    Changes nothing about her."""
    _guard(con)
    now = int(now)
    _schema(con)
    eff = tsettings.effective()
    vals = eff["values"]
    kill = trust.kill_state()
    since = kill["since"]

    # The skill tree first (every 10 minutes): its two scores go in this row.
    try:
        import rivia_skills as skills
        skills.tick(con, now, killed=bool(kill["killed"]), half_life_days=tsettings.sat_tune(vals)["half_life_days"])
        sk_state = skills.latest(con) or {}
    except Exception as e:  # noqa: BLE001  (the skill tree failing never stops Step 6)
        print("rivia: skill tree skipped a tick (%s)" % type(e).__name__, file=sys.stderr)
        sk_state = {}
    signals = sat.rows(con)
    conf = aconf.confidence(sat.scored_corrections(signals, since), now, tsettings.area_tune(vals), since)
    prev = last_state(con) or {}
    prev_flags = [f["area"] for f in prev.get("flags", [])]
    fl = aconf.flags(conf, prev_flags, tsettings.area_tune(vals))
    for f in fl:
        if f["area"] not in prev_flags:
            trust.log_action(con, "flag_on", f["area"], "%s (sure %.2f)" % (f["say"], f["value"]), "code", now)
    for a in prev_flags:
        if a not in [f["area"] for f in fl]:
            trust.log_action(con, "flag_off", a, "back over the clear line", "code", now)

    problems = list(eff["problems"])
    if kill["problem"]:
        problems.append(kill["problem"] + ", so the off switch reads ON")
    row = {
        "at": now, "scores": sk_state.get("scores") or {},
        "confidence": conf, "flags": fl, "caution": aconf.caution_lines(fl),
        "killed": kill["killed"], "counting_since": since,
        "settings": {"edited": eff["changed"]}, "problems": problems, "shadow": True,
    }
    if not _same(row, prev) or now - (prev.get("at") or 0) >= STATE_EVERY_S:
        con.execute("insert or replace into trust_state values(?,?)", (now, json.dumps(row, sort_keys=True,
                                                                                         default=str)))
        con.execute("delete from trust_state where at < ?", (now - STATE_KEEP_S,))
    return row


def main(argv):
    """`rivia trust` (show), `rivia trust kill` / `rivia trust unkill` (the off switch, from the tablet's terminal)."""
    import sys
    import rivia_normal as normal
    c = normal.db_open()
    try:
        if argv and argv[0] in ("kill", "unkill"):
            k = trust.set_kill(argv[0] == "kill", door="termux", note=" ".join(argv[1:]) or None, con=c)
            print("off switch is %s" % ("ON: every skill back to asking first, counting starts over" if k["killed"]
                                        else "cleared"))
            return 0
        if argv:
            print("use: rivia trust | rivia trust kill [note] | rivia trust unkill [note]", file=sys.stderr)
            return 2
        print(json.dumps({"state": last_state(c), "actions": trust.actions(c, 10),
                          "kill": trust.kill_state()}, indent=1, default=str))
        return 0
    finally:
        c.close()


if __name__ == "__main__":
    import sys
    sys.exit(main(sys.argv[1:]))
