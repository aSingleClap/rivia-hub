"""Emotion spec Step 6.3: your corrections and your satisfaction. Throwaway body.db, never touches ~/rivia.
  1. who can write: thumbs only from the app's button, words only from the app's words door, never her
  2. values: thumbs and words +1/-1; quiet days can't be written any more (Dec 7, D1)
  3. a later thumb for a day takes an old stored quiet row off (counted once)
  4. is_quiet_good is retired (Dec 7, piece 3b); the satisfaction number is gone too (Dec 7, D3 follow-up)
  5. Layer 6 scores only corrections about a wrong or made-up answer or an ignored rule (scored_corrections)
  6. every correction is about her answers in chat
  7. your words: tablet code hears praise or a correction (any thanks or approval, any correction or complaint about
     her); unsure, a question or both means nothing
  8. refuses emotion.db; no fear words
    python test_satisfaction.py
"""
import os, sqlite3, sys, tempfile

import _paths  # tests/_paths.py: the one place tests learn where the code is
_paths.add_code_to_path()
import rivia_satisfaction as sat  # noqa: E402

COUNT = {"n": 0}
DAY = 86400
NOW = 1_800_000_000


def ok(cond, label):
    assert cond, label
    COUNT["n"] += 1
    print("  ok ·", label)


def raises(fn, code):
    try:
        fn()
    except sat.FeedbackError as e:
        return e.code == code
    return False


con = sqlite3.connect(":memory:", isolation_level=None)

print("1. who can write")
ok(raises(lambda: sat.add(con, "thumb", 1, door="gemini", day="2026-12-01", now=NOW), "not_allowed"),
   "a thumb from anywhere but the app's button is refused")
ok(raises(lambda: sat.add(con, "quiet", 0.5, door="judge", day="2026-12-01", now=NOW), "bad_source"),
   "a quiet day can't be written by anyone any more (Dec 7: no plans, no quiet good days)")
ok(raises(lambda: sat.add(con, "quiet", 0.5, door="app_button", day="2026-12-01", now=NOW), "bad_source"),
   "not even from the app's button")
ok(raises(lambda: sat.add(con, "words", 1, door="app", day="2026-12-01", now=NOW), "not_allowed"),
   "words only through the app's words door (read by tablet code), never another door")
ok(raises(lambda: sat.add(con, "edit", -1, door="app_button", day="2026-12-01", now=NOW), "bad_source"),
   "edits aren't a signal at all (your 'Edits dont always necessarily mean she is wrong')")

print("2. values")
ok(raises(lambda: sat.add(con, "thumb", 5, door="app_button", day="2026-12-01", now=NOW), "bad_value"), "thumbs are +1 or -1")
ok(raises(lambda: sat.add(con, "thumb", True, door="app_button", day="2026-12-01", now=NOW), "bad_value"), "true isn't +1")
ok(raises(lambda: sat.add(con, "thumb", 1, door="app_button", day="Dec 1", now=NOW), "bad_value"), "day must be a date")
# an old quiet row from before Dec 7 is still on disk: put it in directly, as the old judge did
sat.rows(con)
con.execute("insert into trust_feedback(at, day, source, value, area, door) values(?,?,?,?,?,?)",
            (NOW, "2026-12-01", "quiet", 0.5, "chat", "judge"))

print("3. counted once")
sat.add(con, "thumb", -1, door="app_button", day="2026-12-01", now=NOW + 3600, message_id="m1",
        text="Leave the farm at 11:55 to be home by noon")
srcs = [r["source"] for r in sat.rows(con) if r["day"] == "2026-12-01"]
ok(srcs == ["thumb"], "your thumb replaced the old quiet signal for that day: %r" % srcs)

print("4. the quiet good day judge is retired; there is no satisfaction number any more")
ok(not hasattr(sat, "is_quiet_good"), "is_quiet_good is gone (it needed day plans, which went with scheduling)")
ok(not hasattr(sat, "satisfaction") and not hasattr(sat, "QUIET_WEIGHT") and not hasattr(sat, "WORDS_WEIGHT"),
   "no satisfaction number from praise and thumbs (Dec 7, D3 follow-up): Layer 6 scores two other things")
ok(not hasattr(sat, "corrections"), "the all-thumbs corrections list is gone: only scored_corrections is left")

print("5. which corrections Layer 6 scores")
ok(sat.correction_kind("that's wrong") == "accuracy" and sat.correction_kind("you made that up") == "accuracy"
   and sat.correction_kind("you're hallucinating") == "accuracy", "wrong, made up, hallucinating: about making things up")
ok(sat.correction_kind("you forgot") == "rules" and sat.correction_kind("i already told you") == "rules"
   and sat.correction_kind("you ignored my rule") is None and sat.correction_kind("you ignored") == "rules",
   "forgot, ignored, 'I already told you': about following her rules")
ok(sat.correction_kind("you messed it up") == "other" and sat.correction_kind("that is not good enough") == "other"
   and sat.correction_kind("thanks") is None, "other complaints are corrections but not scored; praise isn't one")
rows_ = [
    {"at": NOW, "source": "words", "value": -1.0, "note": "heard: that's wrong"},
    {"at": NOW, "source": "words", "value": -1.0, "note": "heard: i already told you"},
    {"at": NOW, "source": "words", "value": -1.0, "note": "heard: you messed it up"},
    {"at": NOW, "source": "words", "value": 1.0, "note": "heard: thanks"},
    {"at": NOW, "source": "thumb", "value": -1.0, "note": None},
    {"at": NOW - 100, "source": "words", "value": -1.0, "note": "heard: you made that up"},
]
sc = sat.scored_corrections(rows_)
ok([r["kind"] for r in sc] == ["accuracy", "rules", "accuracy"],
   "scored: wrong or made-up and ignored-rule words only; not other complaints, praise or a thumbs-down button: %s"
   % [r["kind"] for r in sc])
ok(len(sat.scored_corrections(rows_, since=NOW - 50)) == 2, "the off switch's fresh start ignores older ones")


print("6. areas: every correction is about her answers in chat (Dec 6: the day-plan areas went with scheduling)")
for text in ("The ride from the farm to home took longer", "Your workout starts at 6", "That broke your farm rule",
             "Sounds good!"):
    ok(sat.area_from_text(text) == "chat", "%r -> %s" % (text, sat.area_from_text(text)))
r = sat.add(con, "thumb", 1, door="app_button", day="2026-12-02", now=NOW, text="Your workout starts at 6")
ok(r["area"] == "chat", "a thumbs up doesn't name an area (only corrections lower one)")

print("7. your words")
cases = {
    # praise, thanks, approval: a thumbs up
    "Thanks": 1.0, "thank you so much": 1.0, "Yeah that's perfect": 1.0, "Great job": 1.0, "You\u2019re right": 1.0,
    "That works, thanks": 1.0, "I appreciate it": 1.0, "nailed it": 1.0, "Sounds good!": 1.0, "that was helpful": 1.0,
    # correction, complaint, "I told you": a thumbs down
    "That's wrong, the farm ride is 5 minutes": -1.0, "You forgot my gym time": -1.0, "That is not good enough": -1.0,
    "I think that won't work": -1.0, "you made that up": -1.0, "you're hallucinating": -1.0,
    "That's not what I asked": -1.0, "I already told you": -1.0, "you ignored my rule": -1.0, "Rivia, try again": -1.0, "try again": None,
    # scheduling words alone no longer count either way (Dec 7, D5)
    "Good plan": None, "That is not a good plan": None, "wrong time for the farm": None, "bad plan": None,
    # unsure, a question, both, or just life
    "Is this right": None, "looks good?": None, "Thanks but that's wrong": None, "not perfect": None, "No thanks": None,
    "What's wrong with my bike": None, "UGH THIS DAMN BUS, I'm so stressed": None, "good morning": None, "": None,
}
for text, want in cases.items():
    got, heard = sat.read_words(text, after_reply=True)   # the usual case: it comes right after her reply
    ok(got == want, "%r -> %s (%s)" % (text, {1.0: "praise", -1.0: "correction", None: "nothing"}[want], heard))
print("7b. D5 fix (Jordan, Dec 7 10:08 PM): a phrase counts only when it is aimed at her or at her last answer")
for text, why in (("The weather is great", "bare praise word about something else"),
                  ("Great", "a bare great"), ("perfect", "a bare perfect"), ("awesome!", "a bare awesome"),
                  ("excellent", "a bare excellent"), ("that restaurant was excellent", "excellent about a restaurant"),
                  ("Try again later, the store is closed", "try again later, about something else"),
                  ("try again", "a bare try again"), ("A made-up holiday called Tuesday Eve", "a made-up holiday"),
                  ("They're making it up as they go", "they're making it up"),
                  ("made-up", "a bare made-up"), ("the doctor says the whole thing is made up", "someone else's made up"),
                  ("the printer doesn't work again", "the printer"), ("this doesn't work", "this doesn't work, not after her reply"),
                  ("that's perfect for the weekend away", "that's perfect, not after her reply"),
                  ("That sounds good for dinner", "that sounds good, not after her reply"),
                  ("that's wrong, my sister said the bus was at 5", "that's wrong about someone else, not after her reply")):
    ok(sat.read_words(text)[0] is None, "%s: %r counts for nothing" % (why, text))
for text, want in (("this doesn't work", -1.0), ("That's perfect", 1.0), ("that's wrong", -1.0), ("Great job", 1.0)):
    ok(sat.read_words(text, after_reply=True)[0] == want, "%r right after her reply counts" % text)
for text, want in (("you made that up", -1.0), ("that's perfect, Rivia", 1.0), ("Rivia, try again", -1.0), ("thanks", 1.0),
                   ("I already told you", -1.0), ("great answer", 1.0), ("you're awesome", 1.0), ("you forgot", -1.0),
                   ("you're making it up", -1.0), ("stop making stuff up", -1.0), ("you're right", 1.0)):
    ok(sat.read_words(text)[0] == want, "%r is aimed at her by itself: it counts without her reply" % text)
ok(sat.read_words("that's perfect", after_reply=False)[0] is None, "the same words with no reply to point at: nothing")
ok(sat.right_after_reply("Sure, 5 minutes", 1_000_000 + 60_000, 1_000_000)
   and sat.right_after_reply("Sure", None, None) and not sat.right_after_reply(None, 1, 0)
   and not sat.right_after_reply("Sure", 1_000_000 + 3_600_000, 1_000_000) and not sat.right_after_reply("  ", 5, 4)
   and not sat.right_after_reply("Sure", 1_000, 2_000), "right after her reply: she spoke, within 30 minutes, in order")
ok(sat.correction_kind("made-up") is None and sat.correction_kind("try again") is None,
   "an old stored 'made-up' or 'try again' mark isn't scored by Layer 6 any more")
ok(sat.read_words("Thanks. Is the gym open?")[0] == 1.0, "a question after the praise doesn't cancel it")
ok(sat.read_words("x " * 3000 + "thanks")[0] is None, "only the first %d characters are read" % sat.WORDS_MAX)
ok(sat.read_words("Thanks")[0] == 1.0 and sat.read_words("That's wrong", True)[0] == -1.0,
   "thanks is still a thumbs up and a correction a thumbs down for every layer that reads your words")
c2 = sqlite3.connect(":memory:", isolation_level=None)
sat.rows(c2)
c2.execute("insert into trust_feedback(at, day, source, value, area, door) values(?,?,?,?,?,?)",
           (NOW, "2026-12-02", "quiet", 0.5, "chat", "judge"))
sat.add(c2, "words", 1, door="app_words", day="2026-12-02", now=NOW, note="heard: thanks")
ok([r["source"] for r in sat.rows(c2)] == ["words"], "your words that day take an old quiet half point off")

print("8. guards")
d = tempfile.mkdtemp()
emo = sqlite3.connect(os.path.join(d, "emotion.db"))
try:
    sat.add(emo, "thumb", 1, door="app_button", day="2026-12-01", now=NOW)
    ok(False, "emotion.db refused")
except ValueError as e:
    ok("emotion.db" in str(e), "emotion.db is refused")
src = open(_paths.src("rivia_satisfaction.py")).read().lower()
ok(not any(w in src for w in (" fear", "scared", "afraid")), "no fear words")

print("\n%d checks passed" % COUNT["n"])
