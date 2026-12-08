"""Emotion spec Step 6.3: your corrections and your satisfaction. Throwaway body.db, never touches ~/rivia.
  1. who can write: thumbs only from the app's button, words only from the app's words door, never her
  2. values: thumbs and words +1/-1; quiet days can't be written any more (Dec 7, D1)
  3. a later thumb for a day takes an old stored quiet row off (counted once)
  4. is_quiet_good is retired (Dec 7, piece 3b: it needed day plans); stored quiet rows still count and fade
  5. satisfaction starts at 0.5, moves with your signals, fades; there is no quiet weight to adjust
  6. every correction is about her answers in chat
  7. your words: tablet code hears praise or a correction (any thanks or approval, any correction or complaint about
     her); unsure, a question or both means nothing; weight adjustable
  8. refuses emotion.db; no fear words
    python test_satisfaction.py
"""
import os, sqlite3, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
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

print("4. the quiet good day judge is retired")
ok(not hasattr(sat, "is_quiet_good"), "is_quiet_good is gone (it needed day plans, which went with scheduling)")
ok(sat.satisfaction([{"at": NOW, "source": "quiet", "value": 0.5}], NOW)["counts"]["quiet"] == 1,
   "a quiet row already stored still counts")

print("5. the number")
ok(sat.satisfaction([], NOW)["value"] == 0.5, "no signals: 0.5, don't know yet")
ups = [{"at": NOW, "source": "thumb", "value": 1.0}] * 8
downs = [{"at": NOW, "source": "thumb", "value": -1.0}] * 2
s = sat.satisfaction(ups + downs, NOW)
ok(abs(s["value"] - 0.75) < 0.001, "8 up, 2 down: (8+1)/(10+2) = 0.75: %s" % s["value"])
quiet = [{"at": NOW, "source": "quiet", "value": 0.5}] * 4
ok(abs(sat.satisfaction(quiet, NOW)["value"] - 3 / 4.0) < 0.001, "4 quiet days at half = 2 thumbs up: 0.75")
ok(not hasattr(sat, "QUIET_WEIGHT") and "quiet_weight" not in sat.satisfaction.__code__.co_varnames,
   "there is no quiet weight any more (Dec 7, D1)")
q_old = sat.satisfaction([{"at": NOW - 30 * DAY, "source": "quiet", "value": 0.5}], NOW)
ok(abs(q_old["good"] - 0.25) < 0.001, "an old quiet row fades like everything else: half after 30 days")
old = sat.satisfaction([{"at": NOW - 30 * DAY, "source": "thumb", "value": -1.0}], NOW)
ok(abs(old["bad"] - 0.5) < 0.001, "a 30-day-old thumbs down counts half")
ok(sat.satisfaction(downs, NOW, since=NOW + 1)["value"] == 0.5, "the off switch's fresh start ignores older ones")
ok(len(sat.corrections(ups + downs + quiet)) == 2, "only the downs are corrections")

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
    "That's not what I asked": -1.0, "I already told you": -1.0, "you ignored my rule": -1.0, "try again": -1.0,
    # scheduling words alone no longer count either way (Dec 7, D5)
    "Good plan": None, "That is not a good plan": None, "wrong time for the farm": None, "bad plan": None,
    # unsure, a question, both, or just life
    "Is this right": None, "looks good?": None, "Perfect but that's wrong": None, "not perfect": None, "No thanks": None,
    "What's wrong with my bike": None, "UGH THIS DAMN BUS, I'm so stressed": None, "good morning": None, "": None,
}
for text, want in cases.items():
    got, heard = sat.read_words(text)
    ok(got == want, "%r -> %s (%s)" % (text, {1.0: "praise", -1.0: "correction", None: "nothing"}[want], heard))
ok(sat.read_words("Thanks. Is the gym open?")[0] == 1.0, "a question after the praise doesn't cancel it")
ok(sat.read_words("x " * 3000 + "thanks")[0] is None, "only the first %d characters are read" % sat.WORDS_MAX)
w_up = {"at": NOW, "day": "d", "source": "words", "value": 1.0}
ok(sat.satisfaction([w_up], NOW)["value"] == sat.satisfaction([dict(w_up, source="thumb")], NOW)["value"],
   "your words count as much as a thumb to start")
ok(sat.satisfaction([w_up], NOW, words_weight=0)["value"] == 0.5, "words weight 0 turns them off")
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
src = open(os.path.join(HERE, "rivia_satisfaction.py")).read().lower()
ok(not any(w in src for w in (" fear", "scared", "afraid")), "no fear words")

print("\n%d checks passed" % COUNT["n"])
