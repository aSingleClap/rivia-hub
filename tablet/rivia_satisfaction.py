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
#           /phone/v1/trust/words (door app_words). read_words() below, plain code with a fixed phrase list, decides
#           praise, correction, or neither. Rivia never decides it: she'd be grading her own work. Your message's
#           text is not kept; only what was heard ("that's wrong") goes in the note.
# Old "quiet" rows (a day you said nothing, +0.5, written by a judge that went with scheduling) can still be on disk.
# Nothing writes them or reads them for a score any more; they just age out (KEEP_DAYS).
#
# A down signal (thumbs down, or "that's wrong") is also a correction: 6.4 lowers her confidence in her answers in
# chat (every correction is about "chat" since Dec 6).
#
# Dec 7 (D3 follow-up): Layer 6 no longer works out a satisfaction number from praise and thumbs. It scores two things
# only, how much she makes things up and how well she follows her prompts and rules (rivia_skills). Thumbs and
# praise are still recorded here and still feed the other layers that read your words.
#
# Who can write: only the app's doors (thumbs, and your words as read by read_words).
# Never Gemini, never a tool, never Rivia. She can't give herself a thumbs up.
import json
import re

SOURCES = {"thumb": ("app_button",), "words": ("app_words",)}
VALUES = {"thumb": (1.0, -1.0), "words": (1.0, -1.0)}
WORDS_MAX = 4000              # longest message read for praise or correction
HALF_LIFE_DAYS = 30.0         # an old hit or miss counts half after this long (Layer 6's fade, adjustable in the app)
KEEP_DAYS = 120
TEXT_MAX = 500
NOTE_MAX = 200

SCHEMA = """
create table if not exists trust_feedback(
    id integer primary key autoincrement, at integer not null, day text not null, source text not null,
    value real not null, area text not null, door text not null, message_id text, text text, note text,
    late integer not null default 0);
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
# Dec 7 (D5 fix, Jordan 10:08 PM): a phrase counts only when it is aimed at her or at her last answer. Bare praise words
# ("great", "perfect", "awesome", "excellent", "fantastic", ...), "try again", "made-up" and "making it up" are gone:
# "the weather is great", "try again later" or "a made-up holiday" aren't about her. A phrase counts when it says so
# itself (it has "you", "I", "your", an answer, reply or "Rivia" in it: "you made that up", "I already told you",
# "great answer", "thanks") or when the message comes right after her reply (the app sends reply_text; "that's perfect",
# "this doesn't work", "that's wrong" need that, or her name in the message). Otherwise nothing is counted.
# Dec 7 (D3 follow-up): corrections come in three kinds, because Layer 6 now scores only two things: how much she makes
# things up (ACCURACY) and how well she follows her prompts and rules (RULES). Any other complaint (OTHER) still
# counts as a thumbs down for everything else that reads your words, but isn't scored by Layer 6.
WRONG_ACCURACY = (
    # wrong, incorrect, not right
    r"(?:that|this|it)(?:'s| is| was) (?:just |totally |completely |all )?(?:wrong|incorrect|false|not (?:right|correct|true))",
    r"(?:that|this|it) isn'?t (?:right|correct|true)", r"you'?re (?:so |totally |completely )?wrong", r"you are wrong",
    r"wrong (?:answer|again|one)", r"incorrect", r"you (?:did|got|have) (?:something|it|that|this|that one) wrong",
    r"you did something wrong", r"you got (?:it|that|this) (?:all )?wrong",
    # made up, hallucinated, never happened
    r"you (?:made|are making|'?re making) (?:that|it|this|stuff|things) up", r"you(?:'?re| are) making (?:that|it|this|stuff|things) up",
    r"you(?:'?re| are| have| 've) hallucinat(?:ed|ing)", r"hallucinat(?:ed|ing) (?:that|it|this)", r"that never happened",
    r"i never (?:said|told you|asked)",
    r"that'?s not what i (?:said|meant)", r"not what i (?:said|meant)", r"stop making (?:that|it|this|stuff|things) up",
)
WRONG_RULES = (
    # ignored, forgot, missed her instructions, prompts or rules
    r"you (?:forgot|ignored|missed|misunderstood|didn'?t (?:listen|follow|read))",
    r"you (?:still|again) (?:forgot|ignored|missed)", r"i (?:already|just) told you", r"i said (?:not|don'?t|no|never)",
    r"stop (?:ignoring|forgetting)", r"you'?re not listening", r"that'?s not what i (?:asked|wanted)",
    r"not what i (?:asked|wanted)",
)
WRONG_OTHER = (
    r"you messed (?:it |that |this )?up", r"you screwed (?:it |that |this )?up", r"you broke (?:it|that|this)",
    # doesn't work, off, not good enough
    r"(?:that|this|it) doesn'?t work", r"(?:that|this|it) (?:won'?t|will not) work", r"(?:that|this) is off",
    r"that'?s off", r"you'?re off", r"(?:that|this|it)(?:'s| is| was)? not (?:good enough|good|great|helpful|useful)",
    r"unhelpful", r"(?:that|this)(?:'s| is| was) (?:bad|terrible|awful|useless|nonsense|garbage|a mess|a lie|not helpful)",
    r"you'?re (?:useless|terrible|awful|no help|not helping)", r"that'?s not it", r"no,? that'?s not",
    r"(?:rivia,? try again|try again,? rivia)",
)
WRONG_PHRASES = WRONG_ACCURACY + WRONG_RULES + WRONG_OTHER
GOOD_PHRASES = (
    # thanks
    r"thank you", r"thanks?", r"thx", r"much appreciated", r"(?:i )?appreciate (?:it|that|this|you)",
    # good, great, perfect
    r"(?:good|great|nice|awesome|excellent|fantastic|amazing|wonderful|solid|brilliant|perfect) "
    r"(?:job|work|answer|call|catch|one|point|idea|response|reply|stuff|girl|bot)",
    r"well done", r"nailed it", r"spot on", r"nice one", r"you rock", r"you'?re (?:the best|awesome|amazing|great|a lifesaver|a star)",
    # right, correct, works, helps
    r"(?:that'?s|that is|that was|it'?s|it was|this is|this was) (?:exactly |absolutely |totally |very |really )?(?:right|correct|"
    r"great|good|perfect|awesome|excellent|helpful|what i (?:needed|wanted|meant))", r"exactly (?:right|correct|what i)", r"you'?re (?:right|correct)", r"you are (?:right|correct)",
    r"(?:that|this|it) (?:works|worked|helps|helped|makes sense)", r"that'?s helpful", r"very helpful",
    r"(?:that|this|it) looks (?:good|great|perfect|right)", r"looks good", r"sounds good", r"love (?:it|that|this)",
    r"much better", r"that'?s better", r"better now", r"good to know",
)


# A heard phrase that names her, her answer or the speaker is aimed at her on its own.
_SELF_AIMED = re.compile(r"\b(?:you|your|i|me|my|rivia|thanks?|thx|appreciate\w*|answer|reply|response|bot|girl|again|stop)\b")
AFTER_REPLY_MINUTES = 30   # "right after her reply": the message was sent within this long of her reply


def right_after_reply(reply_text=None, sent_at=None, reply_at=None):
    """True when there is a reply of hers this message answers: she said something, and (when both times are known) it
    was at most AFTER_REPLY_MINUTES before. Without her reply text there is no reply to point at."""
    if not isinstance(reply_text, str) or not reply_text.strip():
        return False
    try:
        if sent_at is not None and reply_at is not None:   # the app sends both in milliseconds
            gap = (float(sent_at) - float(reply_at)) / 1000.0
            if gap < 0 or gap > AFTER_REPLY_MINUTES * 60:
                return False
    except (TypeError, ValueError):
        return False
    return True


def read_words(text, after_reply=False):
    """Your message -> (+1.0 praise, -1.0 correction, or None) and what was heard, in plain words.
    A phrase counts only when it is aimed at her: it says so itself, or `after_reply` is true (the message came right
    after her reply, see right_after_reply), or her name is in the message. This is code, not Rivia: she never decides
    whether you praised her."""
    if not isinstance(text, str) or not text.strip():
        return None, "empty"
    t = re.sub(r"[‘’ʼ]", "'", text[:WORDS_MAX].lower())
    aimed = bool(after_reply) or bool(re.search(r"\brivia\b", t))

    def first(phrases, s):
        for p in phrases:
            m = re.search(r"\b%s\b" % p, s)
            if m and (aimed or _SELF_AIMED.search(m.group(0))):
                return m.group(0)
        return None
    bad = first(WRONG_PHRASES, t)
    t_good = t
    if bad:
        t_good = t.replace(bad, " ")
    good = first(GOOD_PHRASES, t_good)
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


def prepare(con):
    _guard(con)
    con.executescript(SCHEMA)
    cols = {r[1] for r in con.execute("pragma table_info(trust_feedback)")}
    if "late" not in cols:
        con.execute("alter table trust_feedback add column late integer not null default 0")
    return con


def add(con, source, value, *, door, day, now, area=None, message_id=None, text=None, note=None, late=False):
    """One signal. Checked: the source's door, its allowed values, sizes. Returns the stored row as a dict."""
    prepare(con)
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
    cur = con.execute("insert into trust_feedback(at, day, source, value, area, door, message_id, text, note, late) "
                      "values(?,?,?,?,?,?,?,?,?,?)", (int(now), day, source, float(value), area, door, message_id,
                                                      text, note, 1 if late else 0))
    # An old quiet row for the same day (written before Dec 7) goes when your thumb or words arrive: counted once.
    con.execute("delete from trust_feedback where day = ? and source = 'quiet'", (day,))
    con.execute("delete from trust_feedback where at < ?", (int(now) - KEEP_DAYS * 86400,))
    return {"id": cur.lastrowid, "at": int(now), "day": day, "source": source, "value": float(value), "area": area}


def rows(con, since=None):
    prepare(con)
    q = "select id, at, day, source, value, area, door, message_id, note from trust_feedback"
    args = ()
    if since is not None:
        q += " where at >= ?"
        args = (int(since),)
    keys = ("id", "at", "day", "source", "value", "area", "door", "message_id", "note")
    return [dict(zip(keys, r)) for r in con.execute(q + " order by at, id", args)]


def correction_kind(heard):
    """What a heard correction was about: "accuracy" (wrong, made up), "rules" (forgot, ignored, "I already told
    you") or "other". None when it isn't one of the correction phrases. `heard` is the phrase read_words found."""
    t = re.sub(r"[‘’ʼ]", "'", str(heard or "").lower()).strip()
    for kind, phrases in (("accuracy", WRONG_ACCURACY), ("rules", WRONG_RULES), ("other", WRONG_OTHER)):
        if any(re.fullmatch(p, t) for p in phrases):
            return kind
    return None


def scored_corrections(signals, since=None):
    """The down signals Layer 6 scores (Dec 7, D3 follow-up): your words correcting a wrong or made-up answer, or an
    ignored or forgotten rule, each with its kind. 6.4 lowers her confidence from these. A thumbs-down button gives no
    reason, and other complaints aren't about either, so neither is scored here (other layers still read them)."""
    out = []
    for s in signals:
        if s["source"] != "words" or s["value"] >= 0 or (since is not None and s["at"] < since):
            continue
        kind = correction_kind(str(s.get("note") or "").replace("heard:", "", 1))
        if kind in ("accuracy", "rules"):
            out.append(dict(s, kind=kind))
    return out


if __name__ == "__main__":
    print(json.dumps({"example_area": area_from_text("That's wrong")}, indent=1))
