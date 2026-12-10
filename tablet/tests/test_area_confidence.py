"""Emotion spec Step 6.4 + 6.5: how sure she is in each area, and double-check flags. Pure.
Dec 7 (refactor piece 3b): the day-plan verdicts input is gone; areas come from your corrections only.
  1. your corrections (thumbs down, "that's wrong") lower an area; confidence() takes no verdicts any more
  2. counted once: one strike per area per day, however many corrections
  3. it fades by half in a week, never goes under the floor, never above 1.0, and only that area moves
  4. flags: on under 0.70, off over 0.80, in plain words; logged only
    python test_area_confidence.py
"""
import inspect, os, sys

import _paths  # tests/_paths.py: the one place tests learn where the code is
_paths.add_code_to_path()
import rivia_area_confidence as ac  # noqa: E402

COUNT = {"n": 0}
DAY = 86400
NOW = 1_800_000_000


def ok(cond, label):
    assert cond, label
    COUNT["n"] += 1
    print("  ok ·", label)


def down(day, area, at=NOW, source="thumb"):
    return {"day": day, "area": area, "at": at, "value": -1.0, "source": source}


print("1. corrections only")
ok(list(inspect.signature(ac.confidence).parameters)[:2] == ["corrections", "now"],
   "confidence(corrections, now, ...): no verdicts input")
ok(list(inspect.signature(ac.strikes).parameters) == ["corrections", "since"], "strikes(corrections, since)")
ok(ac.confidence([], NOW) == {}, "no corrections: every area at 1.0")
c = ac.confidence([down("d1", "chat")], NOW)
ok(abs(c["chat"]["value"] - 0.85) < 0.001, "one thumbs down: that area to 0.85")
c = ac.confidence([down("d1", "chat", source="words")], NOW)
ok(abs(c["chat"]["value"] - 0.85) < 0.001, "your \"that's wrong\" counts the same")

print("2. counted once")
c = ac.confidence([down("d1", "chat"), down("d1", "chat", source="words"), down("d1", "chat")], NOW)
ok(c["chat"]["strikes"] == 1 and abs(c["chat"]["value"] - 0.85) < 0.001,
   "three corrections on the same area and day: one strike")
c = ac.confidence([down("d1", "chat"), down("d2", "chat")], NOW)
ok(c["chat"]["strikes"] == 2, "two different days: two strikes")

print("3. fades, floor, only that area")
c = ac.confidence([down("d1", "chat", at=NOW - 7 * DAY)], NOW)
ok(abs(c["chat"]["value"] - 0.925) < 0.001, "a week later the cost is half (0.925)")
ok(ac.confidence([down("d1", "chat", at=NOW - 60 * DAY)], NOW) == {}, "two months later it's gone")
many = [down("d%d" % i, "chat") for i in range(20)]
ok(ac.confidence(many, NOW)["chat"]["value"] == ac.FLOOR, "twenty bad days: stops at the floor 0.30")
ok(set(ac.confidence(many, NOW)) == {"chat"}, "no other area moves")
ok(ac.confidence([down("d1", "chat", at=NOW - DAY)], NOW, since=NOW - 3600) == {},
   "the off switch's fresh start ignores what came before")
ok(abs(ac.confidence([down("d1", "chat")], NOW, tune={"penalty": 0.2})["chat"]["value"] - 0.8) < 0.001,
   "the penalty is adjustable")

print("4. flags")
c = ac.confidence([down("d1", "chat"), down("d2", "chat")], NOW)  # 0.70
c3 = ac.confidence([down("d%d" % i, "chat") for i in range(3)], NOW)    # 0.55
f = ac.flags(c3)
ok(len(f) == 1 and f[0]["say"] == "double-check her answers in chat",   # Dec 6: every area is chat now
   "under 0.70: flagged in plain words: %r" % f[0]["say"])
ok(ac.flags(c) == [], "exactly 0.70 isn't under the line")
mid = {"chat": {"value": 0.75, "strikes": 1, "words": "her answers in chat"}}
ok(ac.flags(mid) == [] and len(ac.flags(mid, prev=["chat"])) == 1,
   "0.75: not flagged fresh, but a flag already on stays until over 0.80 (no flicker)")
ok(ac.caution_lines(f)[0].startswith("verify before answering about"), "caution line built for later, logged only")
ok(ac.flags(c3, tune={"flag_below": 0.5, "flag_clear": 0.6}) == [], "the lines are adjustable")

print("\n%d checks passed" % COUNT["n"])
