# rivia_satisfaction.py: your corrections and your satisfaction (emotion spec, Step 6.3). DRAFT.
#
# Spec, Step 6: "First signal to implement: user corrections ("no, that's wrong")". Trust "is computed by code from
# Jordan's confirmations and corrections; she never writes it."
#
# Jordan (Nov 23): "I will verbally confirm with her that a plan is good, i will let her know if she did something
# wrong, we can add a thumbs up and thumbs down to messages too." Dec 7 (refactor piece 3e, D1 and D5): scheduling is
# gone, so there are no plans and no quiet good days any more. Any positive reinforcement from Jordan is a thumbs up
# and any negative reinforcement (a correction or a complaint about her) is a thumbs down.
#
# So there are two kinds of signal, each kept as one row in body.db's trust_feedback table:
#   thumb   a thumbs up (+1) or down (-1) on one of her messages, from the app's button (door app_button)
#   words   you telling her "thanks, that's perfect" (+1) or "that's wrong" (-1). Your chats go phone -> Google and
#           never pass the tablet, so the app sends a copy of each message you type in a Rivia chat to
#           /app/trust/words (door app_words). read_words() below, plain code with a fixed phrase list, decides
#           praise, correction, or neither. Rivia never decides it: she'd be grading her own work. Your message's
#           text is not kept; only what was heard ("that's wrong") goes in the note.
# Old "quiet" rows (a day you said nothing, +0.5, written by a judge that went with scheduling) can still be on disk.
# Nothing writes them any more; satisfaction() still reads them so they fade out with everything else.
#
# A down signal (thumbs down, or "that's wrong") is also a correction: 6.4 lowers her confidence in her answers in
# chat (every correction is about "chat" since Dec 6).
#
# Satisfaction number: (good + 1) / (good + bad + 2), with older signals fading (half after 30 days). It starts at
# 0.5, "don't know yet", and needs real signals to move. "Evidence" is how much signal is behind it.
#
# Who can write: only the app's doors (thumbs, and your words as read by read_words).
# Never Gemini, never a tool, never Rivia. She can't give herself a thumbs up.
import json
import re

SOURCES = {"thumb": ("app_button",), "words": ("app_words",)}
VALUES = {"thumb": (1.0, -1.0), "words": (1.0, -1.0)}
WORDS_WEIGHT = 1.0            # your words count as much as a thumb. 0 turns words off. Adjustable in the app.
WORDS_MAX = 4000              # longest message read for praise or correction
HALF_LIFE_DAYS = 30.0         # an old signal counts half after this long
KEEP_DAYS = 120
TEXT_MAX = 500
NOTE_MAX = 200

SCHEMA = """
create table if not exists trust_feedback(
    id integer primary key autoincrement, at integer not null, day text not null, source text not null,
    value real not null, area text not null, door text not null, message_id text, text text, note text);
"""

class FeedbackError(ValueError):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code = code


def area_from_text(text):
    """The area a correction is about. Always 'chat' since Dec 6 (refactor piece 2): the day-plan areas (rides,
    arrivals, pins, rules) went with scheduling, and every correction is about her answers in chat."""
    return "chat"


# Your words (6.3). Plain phrases, whole words, lower case, curly quotes made straight. Any positive reinforcement is
# a thumbs up (praise, thanks, approval) and any negative reinforcement aimed at her answer is a thumbs down
# (correction, complaint, "I told you"). Dec 7 (D5): the scheduling words (plan, ride, pin, route, shift) are gone.
# A message that has both a praise and a correction, or asks a question about them ("is that right?"), counts as
# neither: when unsure, nothing. Corrections are checked first, so "that's not right" is a correction, never praise.
# Frustration that isn't about her ("this damn bus") has no phrase here on purpose: it isn't a verdict on her.
WRONG_PHRASES = (
    # wrong, incorrect, not right
    r"(?:that|this|it)(?:'s| is| was) (?:just |totally |completely |all )?(?:wrong|incorrect|false|not (?:right|correct|true))",
    r"(?:that|this|it) isn'?t (?:right|correct|true)", r"you'?re (?:so |totally |completely )?wrong", r"you are wrong",
    r"wrong (?:answer|again|one)", r"incorrect", r"you (?:did|got|have) (?:something|it|that|this|that one) wrong",
    r"you did something wrong", r"you got (?:it|that|this) (?:all )?wrong",
    # made up, hallucinated, not what I said
    r"you (?:made|are making|'?re making) (?:that|it|this|stuff|things) up", r"making (?:that|it|this|stuff|things) up",
    r"made[- ]up", r"hallucinat(?:ed|ing|ion|ions)", r"that never happened", r"i never (?:said|told you|asked)",
    r"that'?s not what i (?:said|asked|meant|wanted)", r"not what i (?:said|asked|meant|wanted)",
    # ignored, forgot, missed her instructions
    r"you (?:forgot|ignored|missed|misunderstood|didn'?t (?:listen|follow|read))", r"you (?:still|again) (?:forgot|ignored|missed)",
    r"i (?:already|just) told you", r"i said (?:not|don'?t|no|never)", r"stop (?:ignoring|forgetting|making)",
    r"you messed (?:it |that |this )?up", r"you screwed (?:it |that |this )?up", r"you broke (?:it|that|this)",
    # doesn't work, off, not good enough
    r"(?:that|this|it) doesn'?t work", r"(?:that|this|it) (?:won'?t|will not) work", r"(?:that|this) is off",
    r"that'?s off", r"you'?re off", r"(?:that|this|it)(?:'s| is| was)? not (?:good enough|good|great|helpful|useful)", r"unhelpful",
    r"(?:that|this)(?:'s| is| was) (?:bad|terrible|awful|useless|nonsense|garbage|a mess|a lie|not helpful)",
    r"you'?re (?:useless|terrible|awful|no help|not helping|not listening)", r"try again",
    r"that'?s not it", r"no,? that'?s not",
)
GOOD_PHRASES = (
    # thanks
    r"thank you", r"thanks?", r"thx", r"much appreciated", r"(?:i )?appreciate (?:it|that|this|you)",
    # good, great, perfect
    r"(?:good|great|nice|awesome|excellent|fantastic|amazing|wonderful|solid|brilliant|perfect) "
    r"(?:job|work|answer|call|catch|one|point|idea|response|reply|stuff|girl|bot)",
    r"great", r"well done", r"nailed it", r"spot on", r"nice one", r"perfect", r"awesome", r"excellent", r"fantastic",
    r"brilliant", r"wonderful", r"you rock", r"you'?re (?:the best|awesome|amazing|great|a lifesaver|a star)",
    # right, correct, works, helps
    r"(?:that'?s|that is|that was|it'?s|it was|this is|this was) (?:exactly |absolutely |totally |very |really )?(?:right|correct|great|good|helpful|what i "
    r"(?:needed|wanted|meant))", r"exactly (?:right|correct|what i)", r"you'?re (?:right|correct)", r"you are (?:right|correct)",
    r"(?:that|this|it) (?:works|worked|helps|helped|makes sense)", r"that'?s helpful", r"very helpful",
    r"(?:that|this|it) looks (?:good|great|perfect|right)", r"looks good", r"sounds good", r"love (?:it|that|this)",
    r"much better", r"that'?s better", r"better now", r"good to know",
)


def read_words(text):
    """Your message -> (+1.0 praise, -1.0 correction, or None) and what was heard, in plain words.
    This is code, not Rivia: she never decides whether you praised her."""
    if not isinstance(text, str) or not text.strip():
        return None, "empty"
    t = re.sub(r"[‘’ʼ]", "'", text[:WORDS_MAX].lower())
    bad = next((m.group(0) for m in (re.search(r"\b%s\b" % p, t) for p in WRONG_PHRASES) if m), None)
    t_good = t
    if bad:
        t_good = t.replace(bad, " ")
    good = next((m.group(0) for m in (re.search(r"\b%s\b" % p, t_good) for p in GOOD_PHRASES) if m), None)
    if bad and good:
        return None, "heard both \"%s\" and \"%s\", so neither counts" % (good, bad)
    hit = bad or good
    if not hit:
        return None, "no praise or correction heard"
    if good and re.search(r"\b(?:not|isn'?t|wasn'?t|never|hardly|no),?\s+(?:\w+\s+)?$", t_good[:t_good.index(good)]):
        return None, "\"not %s\" is too vague to count either way" % good
    # A question about it isn't feedback: "is that right?", "does this work?", "looks good?"
    i = t.index(hit)
    start = max(t.rfind(c, 0, i) for c in ".!?\n") + 1
    rest = re.split(r"(?<=[.!?\n])", t[i:], maxsplit=1)[0]
    asks = re.match(r"\s*(?:so\s+|and\s+|but\s+)?(?:is|isn'?t|does|doesn'?t|do|did|would|will|can|could|was|are)\b",
                    t[start:i])
    if rest.rstrip().endswith("?") or asks:
        return None, "\"%s\" was in a question, so it doesn't count" % hit
    return (-1.0 if bad else 1.0), hit


def _guard(con):
    for _, name, path in con.execute("pragma database_list").fetchall():
        if name == "main" and path and path.replace("\\", "/").rsplit("/", 1)[-1] == "emotion.db":
            raise ValueError("Step 6 rows never go in emotion.db")


def add(con, source, value, *, door, day, now, area=None, message_id=None, text=None, note=None):
    """One signal. Checked: the source's door, its allowed values, sizes. Returns the stored row as a dict."""
    _guard(con)
    con.executescript(SCHEMA)
    if source not in SOURCES:
        raise FeedbackError("bad_source", "source must be one of %s" % ", ".join(SOURCES))
    if door not in SOURCES[source]:
        raise FeedbackError("not_allowed", "%s signals only come from %s" % (source, " or ".join(SOURCES[source])))
    if isinstance(value, bool) or not isinstance(value, (int, float)) or float(value) not in VALUES[source]:
        raise FeedbackError("bad_value", "%s takes %s" % (source, " or ".join("%+g" % v for v in VALUES[source])))
    for name, v, cap in (("message_id", message_id, 80), ("text", text, TEXT_MAX), ("note", note, NOTE_MAX)):
        if v is not None and (not isinstance(v, str) or len(v) > cap):
            raise FeedbackError("bad_value", "%s must be text up to %d characters" % (name, cap))
    if not isinstance(day, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        raise FeedbackError("bad_value", "day must be YYYY-MM-DD")
    if area is None:
        area = area_from_text(text) if float(value) < 0 else "chat"
    if not isinstance(area, str) or not re.fullmatch(r"[a-z]+(:[a-z|]+)?", area) or len(area) > 40:
        raise FeedbackError("bad_value", "area must be lower case letters, like chat")
    cur = con.execute("insert into trust_feedback(at, day, source, value, area, door, message_id, text, note) "
                      "values(?,?,?,?,?,?,?,?,?)", (int(now), day, source, float(value), area, door, message_id,
                                                     text, note))
    # An old quiet row for the same day (written before Dec 7) goes when your thumb or words arrive: counted once.
    con.execute("delete from trust_feedback where day = ? and source = 'quiet'", (day,))
    con.execute("delete from trust_feedback where at < ?", (int(now) - KEEP_DAYS * 86400,))
    return {"id": cur.lastrowid, "at": int(now), "day": day, "source": source, "value": float(value), "area": area}


def rows(con, since=None):
    con.executescript(SCHEMA)
    q = "select id, at, day, source, value, area, door, message_id, note from trust_feedback"
    args = ()
    if since is not None:
        q += " where at >= ?"
        args = (int(since),)
    keys = ("id", "at", "day", "source", "value", "area", "door", "message_id", "note")
    return [dict(zip(keys, r)) for r in con.execute(q + " order by at, id", args)]


def _fade(age_s, half_life_days):
    return 0.5 ** (max(0.0, age_s) / (half_life_days * 86400.0))


def satisfaction(signals, now, *, words_weight=WORDS_WEIGHT, half_life_days=HALF_LIFE_DAYS, since=None):
    """{"value": 0..1, "good", "bad", "evidence", "counts"} from signal rows. Starts at 0.5 with no evidence.
    Old quiet rows already stored still count at their stored value (+0.5) and fade out with the rest.
    since: ignore signals before this time (after the kill switch, 6.8)."""
    good = bad = 0.0
    counts = {"thumb_up": 0, "thumb_down": 0, "words_good": 0, "words_wrong": 0, "quiet": 0}
    for s in signals:
        if since is not None and s["at"] < since:
            continue
        f = _fade(now - s["at"], half_life_days)
        v = s["value"]
        if s["source"] == "quiet":
            counts["quiet"] += 1
        elif s["source"] == "thumb":
            counts["thumb_up" if v > 0 else "thumb_down"] += 1
        else:
            counts["words_good" if v > 0 else "words_wrong"] += 1
            v = v * words_weight
        if v > 0:
            good += v * f
        else:
            bad += -v * f
    value = (good + 1.0) / (good + bad + 2.0)
    return {"value": round(value, 3), "good": round(good, 3), "bad": round(bad, 3),
            "evidence": round(good + bad, 3), "counts": counts}


def corrections(signals, since=None):
    """The down signals (thumbs down, "that's wrong"): 6.4 lowers her confidence in their area."""
    return [s for s in signals if s["value"] < 0 and s["source"] in ("thumb", "words")
            and (since is None or s["at"] >= since)]


if __name__ == "__main__":
    print(json.dumps({"example_area": area_from_text("That's wrong")}, indent=1))
