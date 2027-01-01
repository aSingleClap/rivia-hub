# rivia_reading.py: Rivia reading Jordan by what he does, not what he says he feels (emotion spec, Step 7).
# Everything here works things out and logs them. Two things reach her: a 7.8 question goes in her talk queue
# (rivia_speak), and a pattern he confirmed becomes one short line for her next reply (adjust_line). Nothing here moves
# her mood, and she never writes any of it.
#
# Jordan's decisions (Nov 24):
#   Situations come from his calendar, read-only ("Your calendar"). Giant is dropped ("Drop giant"): only HMC shifts
#   and days off. So the situations are: before an HMC shift, after an HMC shift, day off, other.
#   No mood button ("I never wanted a mood button"). His mood comes from "my vad scores and what I say", "or me
#   telling her if she asks".
#   His VAD scores: a word list (NRC VAD lexicon) and a Flash read of every typed message, on the tablet
#   ("Every message", "lets do the tablet"). Flash lives in rivia_reading_flash.py.
#
# Pieces in this file:
#   7.1 message facts   per typed message, numbers only: when, length, minutes since her reply, clipped or not,
#                       a correction or not (Step 6's word list), his word-list V/A/D, anything he said about how he
#                       is ("I'm wiped"). Quotable proof lives separately from the reading tables.
#   7.2 situation       from HMC shift events on his calendar ("Work Shift: HMC"). Only shift start and end times are
#                       kept; no titles, places or other events.
#   7.3 his normal      per situation: the middle value and his usual swing for each measure, from his own messages.
#                       Empty until enough messages in that situation.
#   7.4 how far off     the last few messages against his normal there: normal, a bit off, or well off.
#   7.7 pattern guesses repeats the code spots ("after HMC shifts your messages run about 40% shorter"). Guesses until
#                       Jordan confirms or rejects them in the app. Only confirmed ones count.
#   7.8 ask or not      code, not her, decides: weak signal = nothing; unclear = a question for her talk queue; a
#                       confirmed pattern = she quietly fits her next reply to it. Daily cap, and one question a message.
#                       A question counts as asked only once its talk item was really told; his next message within
#                       ANSWER_HOURS is the answer. A brush-off shelves that question, a yes or a no keeps it away that
#                       day. An answer changes nothing else. Switched off, a question that waits is dropped.
#   7.9 second opinion  for personal messages (word list stand-in for Step 3's parked "personal disclosure" event), the
#                       Flash read also says whether another reading is likely. If so, that's a reason to ask.
#   7.10 her mood nudges uncertain valence only. His normal and patterns use the original scores.
# Left out on purpose: 7.5 mood button (dropped), 7.6 voice scores (not built).
#
# Writes reading_* in body.db and uses rivia_checkin_proof for short-lived evidence.
import hashlib
import json
import math
import re
import sqlite3
from pathlib import Path
import statistics
import sys
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")

# ---------- starting numbers (all adjustable in the Layer 7 card, rivia_reading_settings) ----------
TERSE_WORDS = 4               # 7.1 a message this many words or fewer counts as clipped
SHIFT_TITLE = "work shift: hmc"   # 7.2 calendar events whose title starts with this are HMC shifts (fixed, not a card)
AFTER_SHIFT_HOURS = 10.0      # 7.2 "after an HMC shift" lasts this long after the shift ends
CAL_FRESH_HOURS = 6.0         # 7.2 re-read today's shifts after this long (swaps)
CAL_RETRY_MIN = 30.0          # 7.2 after a failed calendar read, wait this long before trying again
MIN_MESSAGES = 25             # 7.3 typed messages in a situation before its normal counts
KEEP_DAYS = 60                # 7.3 his normal is built from the last this many days
RUN_SIZE = 5                  # 7.4 "right now" = his last this many messages...
RUN_HOURS = 3.0               # 7.4 ...within this many hours
BIT_OFF = 1.0                 # 7.4 further from normal than his usual swing = a bit off
WELL_OFF = 2.0                # 7.4 twice his usual swing = well off
PATTERN_DAYS = 10             # 7.7 seen on this many separate days before it's shown as a guess
PATTERN_DIFF = 0.30           # 7.7 a situation has to differ by this much (30%) from his other times
ASKS_PER_DAY = 2              # 7.8 at most this many questions a day
SHELVE_DAYS = 7               # 7.8 a brushed-off topic is left alone this long
STRONG_VALENCE = 0.5          # 7.8 with little data, only a reading this strong is worth a question
MIXED_FLASH_MIN = 0.33        # 7.8 the word list and Flash "disagree a lot" when they point opposite ways and Flash
                              #     rated at least 1 on its -3..3 scale
ANSWER_HOURS = 3.0            # 7.8 his next message this soon after she asked is read as the answer (fixed, not a card)
ADJUST_FRESH_S = 15 * 60      # 7.8 a confirmed pattern fits her reply only this long after his last message (fixed)

# 7.10: halfway is enough for a single source unless there is an explicit ambiguity signal.
LOW_CONFIDENCE = 0.5  # (fixed, not a card)
TINT_MAX = 0.1  # valence runs from -1 to +1 (fixed, not a card)

SITUATIONS = {
    "before_shift": "before an HMC shift",
    "after_shift": "after an HMC shift",
    "day_off": "a day off",
    "other": "other times (during a shift, or the calendar couldn't be read)",
}
# What each measure means, in plain words, and how it's compared.
#   kind "num":  middle value and usual swing (median and spread) of single messages
#   kind "log":  same, on minutes taken as a ratio (a 2 minute reply vs 20 is the same jump as 20 vs 200)
#   kind "rate": share of messages (clipped, corrections); swing is the normal wobble for a handful of messages
MEASURES = {
    "words":   {"kind": "num",  "words": "message length", "unit": "words", "floor": 2.0,
                "up": "writing longer messages", "down": "writing shorter messages"},
    "gap_min": {"kind": "log",  "words": "reply speed", "unit": "minutes", "floor": 0.35,
                "up": "slower to reply", "down": "quicker to reply"},
    "terse":   {"kind": "rate", "words": "clipped messages", "unit": "share", "floor": 0.10,
                "up": "more clipped", "down": "less clipped"},
    "correction": {"kind": "rate", "words": "corrections", "unit": "share", "floor": 0.10,
                   "up": "correcting me more", "down": "correcting me less"},
    "valence": {"kind": "num",  "words": "how pleasant your words read", "unit": "-1 to +1", "floor": 0.15,
                "up": "using lighter words", "down": "using heavier words"},
    "arousal": {"kind": "num",  "words": "how charged your words read", "unit": "-1 to +1", "floor": 0.15,
                "up": "using more charged words", "down": "using calmer words"},
}
WHEN = {"before_shift": "before your shift", "after_shift": "since your shift", "day_off": "today", "other": "today"}

# 7.8 what she's told when a pattern he confirmed is happening now (adjust_line), most useful first. Only how he writes.
# Nothing for how his words read (valence, arousal): she never matches his energy (8.9), so there's nothing to fit.
ADJUST = (
    ("words", "down", "Shorter messages are", "Match that"),
    ("words", "up", "Longer messages are", "Match that"),
    ("terse", "up", "Clipped messages are", "Match that"),
    ("terse", "down", "Fuller messages are", "Match that"),
    ("gap_min", "up", "Slower replies are", "Match his pace"),
    ("gap_min", "down", "Quicker replies are", "Match his pace"),
    ("correction", "up", "Correcting you more is", "Take it in stride"),
)
ADJUST_WHEN = {"before_shift": "before a shift", "after_shift": "after a shift", "day_off": "on a day off"}

# 7.1 what he says about how he is. Starts with "I'm" (or "I am", "feeling"), so "I'm not tired" doesn't match,
# and a question ("am I tired?") is skipped. These are the answer key, not a guess.
SAID = (
    ("tired", r"(?:i'?m|i am|feeling|feel) (?:so |really |pretty |super |kinda |dead )?(?:tired|exhausted|wiped|"
              r"beat|drained|worn out|spent|fried)"),
    ("stressed", r"(?:i'?m|i am|feeling|feel) (?:so |really |pretty |super |kinda )?(?:stressed|overwhelmed|swamped|"
                 r"slammed|under pressure)"),
    ("annoyed", r"(?:i'?m|i am|feeling|feel) (?:so |really |pretty |super |kinda )?(?:annoyed|irritated|pissed|"
                r"frustrated|fed up|aggravated|over it)"),
    ("good", r"(?:i'?m|i am|feeling|feel) (?:so |really |pretty |super )?(?:good|great|doing good|doing well|"
             r"doing great|happy|stoked)"),
    ("fine", r"(?:i'?m|i am) (?:fine|ok|okay|alright|all right)"),
)
SAID_LOW = {"tired", "stressed", "annoyed"}     # labels that agree with a heavier read
SAID_HIGH = {"good"}

# 7.9 stand-in for "this is a personal moment" (Step 3's parked "personal disclosure" event). Only decides whether the
# Flash read also gives a second opinion. Whole words, lower case.
PERSONAL = (r"i feel\b", r"i'?ve been feeling", r"my (?:son|daughter|kid|kids|baby|child|mom|mother|dad|father|"
            r"family|wife|husband|girlfriend|boyfriend|partner|brother|sister|friend)\b", r"\bmiss (?:him|her|them|"
            r"you|it)\b", r"\blonely\b", r"\bhurts?\b", r"\bgrief\b", r"\bpassed away\b", r"\bfuneral\b",
            r"\bdepressed\b", r"\banxious\b", r"\bscared\b", r"\bworried about\b", r"\bpersonal\b",
            r"\bbreak ?up\b", r"\bdivorce\b", r"\bcustody\b")

# 7.8 his answer to a question she really asked (answer_last_ask).
BRUSH = (r"\bi'?m fine\b", r"\bdrop it\b", r"\bnot now\b", r"\bleave it\b", r"\bwhatever\b", r"\bdon'?t worry about "
         r"it\b", r"\bit'?s nothing\b", r"\bforget it\b", r"\bnever ?mind\b", r"\bmove on\b")
YES = (r"^\s*(?:yes|yeah|yep|yup|ya|correct|right|you'?re right|kinda|a bit|a little)\b",)
NO = (r"^\s*(?:no|nope|nah|not really|wrong)\b",)

# 7.8 wording rules, shown on the Layer 7 card. question() below keeps to them.
WORDING_RULES = [
    "Say what you saw, never what he feels: \"you've been quieter than usual since your shift. Am I reading that "
    "right?\", never \"you seem anxious\".",
    "One short question at a time.",
    "Personal things he shares: reflect it back and ask before reading anything into it.",
    "Never say \"I understand\" unless she does. Instead: \"I don't fully get that yet. What's it like for you?\"",
    "If he brushes a question off, drop it.",
]

SCHEMA = """
create table if not exists reading_messages(
    message_id text primary key, at real not null, day text not null, situation text not null,
    words integer not null, gap_min real, terse integer not null, correction integer not null,
    lex_v real, lex_a real, lex_d real, lex_matched integer not null default 0,
    flash_v real, flash_a real, flash_d real, flash_status text not null default 'waiting',
    personal integer not null default 0, other_reading integer, said text, tinted_v real, received real not null,
    text_hash text);
create index if not exists reading_messages_at on reading_messages(at);
create table if not exists reading_shifts(
    day text primary key, shifts text not null, ok integer not null, read_at real not null, note text);
create table if not exists reading_log(
    id integer primary key autoincrement, at real not null, day text not null, kind text not null,
    situation text, topic text, row text not null);
create index if not exists reading_log_at on reading_log(at);
create table if not exists reading_patterns(
    id integer primary key autoincrement, situation text not null, measure text not null, direction text not null,
    state text not null, words text not null, size real not null, days_seen integer not null,
    found_at real not null, updated_at real not null, decided_by text, decided_at real, note text,
    unique(situation, measure, direction));
"""
LOG_KINDS = ("read", "would_ask", "would_adjust", "skip_ask", "check", "answer", "tint")
DECIDE_DOORS = ("app_button",)          # only Jordan's app button confirms or rejects a pattern
NOTE_MAX = 200


class ReadingError(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code = code


def _guard(con):
    for _, name, path in con.execute("pragma database_list").fetchall():
        if name == "main" and path and path.replace("\\", "/").rsplit("/", 1)[-1] == "emotion.db":
            raise ReadingError("wrong_db", "Step 7 rows never go in emotion.db")


def prepare(con):
    _guard(con)
    con.executescript(SCHEMA)
    cols = {r[1] for r in con.execute("pragma table_info(reading_messages)")}
    if "text_hash" not in cols:
        con.execute("alter table reading_messages add column text_hash text")
    if "tinted_v" not in cols:
        con.execute("alter table reading_messages add column tinted_v real")
    return con


def _tune(values=None):
    """The starting numbers, or Jordan's edits from the Layer 7 card. Never raises."""
    if values is not None:
        return values
    try:
        import rivia_reading_settings as rs
        return rs.tune()
    except Exception as e:  # noqa: BLE001  (a broken settings file must not stop reading)
        print("rivia: reading settings unreadable (%s); using the code's numbers." % type(e).__name__,
              file=sys.stderr)
        return code_tune()


def code_tune():
    return {"terse_words": TERSE_WORDS, "after_shift_hours": AFTER_SHIFT_HOURS, "min_messages": MIN_MESSAGES,
            "keep_days": KEEP_DAYS, "run_size": RUN_SIZE, "run_hours": RUN_HOURS, "bit_off": BIT_OFF,
            "well_off": WELL_OFF, "pattern_days": PATTERN_DAYS, "pattern_diff": PATTERN_DIFF,
            "asks_per_day": ASKS_PER_DAY, "shelve_days": SHELVE_DAYS, "strong_valence": STRONG_VALENCE,
            "mixed_flash_min": MIXED_FLASH_MIN, "flash_on": 1}


def _day(at):
    return datetime.fromtimestamp(at, NY).date().isoformat()


def _clean(text):
    return re.sub(r"[‘’ʼ]", "'", (text or "").lower())


# ---------- 7.1 message facts ----------

WORD_RE = re.compile(r"[a-z0-9]+(?:'[a-z]+)?")


def count_words(text):
    return len(WORD_RE.findall(_clean(text)))


def said_label(text):
    """What he said about how he is, or None. Skips a question and a negated one ("I'm not tired")."""
    t = _clean(text)
    for label, pat in SAID:
        m = re.search(r"\b" + pat + r"\b", t)
        if not m:
            continue
        rest = re.split(r"(?<=[.!?\n])", t[m.start():], maxsplit=1)[0]
        if rest.rstrip().endswith("?"):
            continue
        return label
    return None


def is_personal(text):
    t = _clean(text)
    return any(re.search(p, t) for p in PERSONAL)


_LEX = {"loaded": False, "lex": None, "problem": None}


def lexicon():
    """The NRC VAD word list, from the file Jordan downloads (its terms don't allow copying it into the code). Path:
    RIVIA_NRC_LEXICON, or ~/rivia/NRC-VAD-Lexicon-v2.1.txt. Missing = no word-list scores, said plainly."""
    if not _LEX["loaded"]:
        import os
        _LEX["loaded"] = True
        p = os.environ.get("RIVIA_NRC_LEXICON") or os.path.join(
            os.path.expanduser(os.environ.get("RIVIA_DIR", "~/rivia")), "NRC-VAD-Lexicon-v2.1.txt")
        try:
            import baseline
            from pathlib import Path
            if not os.path.isfile(p):
                raise FileNotFoundError(p)
            _LEX["lex"] = baseline.Lexicon(Path(p))
        except (Exception, SystemExit) as e:  # noqa: BLE001
            _LEX["problem"] = ("the NRC word list isn't installed, so there are no word-list scores"
                               if isinstance(e, FileNotFoundError) else
                               "the NRC word list couldn't be read (%s)" % type(e).__name__)
    return _LEX["lex"], _LEX["problem"]


def lexicon_vad(text, lex=None, *, matches=None):
    """His word-list V/A/D (-1..+1). None per axis when no word matched. Pulls toward 0; reads "not happy" as happy."""
    if lex is None:
        lex, _ = lexicon()
    if lex is None:
        return {"v": None, "a": None, "d": None, "matched": 0}
    import baseline
    s = baseline.lexicon_score(text or "", lex, matches=matches)
    return {"v": s["v"], "a": s["a"], "d": s["d"], "matched": s["matched"]}


def facts(text, *, at, reply_at=None, tune=None, lex=None, matches=None):
    """7.1: the numbers kept for one typed message. The text itself is not in the result."""
    import rivia_satisfaction as sat
    t = _tune(tune)
    n = count_words(text)
    gap = None
    if reply_at is not None and reply_at <= at and at - reply_at <= 12 * 3600:
        gap = round((at - reply_at) / 60.0, 3)
    corr, _ = sat.read_words(text, gap is not None and gap <= sat.AFTER_REPLY_MINUTES)
    lv = lexicon_vad(text, lex, matches=matches)
    return {"words": n, "gap_min": gap, "terse": int(n <= t["terse_words"]), "correction": int(corr == -1.0),
            "lex_v": lv["v"], "lex_a": lv["a"], "lex_d": lv["d"], "lex_matched": lv["matched"],
            "said": said_label(text), "personal": int(is_personal(text))}


# ---------- 7.2 situation ----------

def _calendar_read(time_min, time_max):
    """Read-only calendar events, through the same read the 05:30 sign-in check uses. Tests replace CALENDAR."""
    import rivia_gcal
    return rivia_gcal.list_events_between(time_min, time_max)


CALENDAR = _calendar_read


def _parse_shifts(events):
    """HMC shift times only, as (start, end) epoch seconds. Everything else about an event is dropped here."""
    out = []
    for ev in events or []:
        if not isinstance(ev, dict) or ev.get("all_day"):
            continue
        if not str(ev.get("title") or "").strip().lower().startswith(SHIFT_TITLE):
            continue
        try:
            s = datetime.fromisoformat(str(ev["start"]).replace("Z", "+00:00")).timestamp()
            e = datetime.fromisoformat(str(ev["end"]).replace("Z", "+00:00")).timestamp()
        except (KeyError, ValueError):
            continue
        if e > s:
            out.append((s, e))
    return sorted(out)


def shifts_for(con, day, now):
    """Shift times starting on `day` (YYYY-MM-DD, New York), from the cache or one calendar read. (shifts, ok)."""
    prepare(con)
    row = con.execute("select shifts, ok, read_at from reading_shifts where day = ?", (day,)).fetchone()
    today = _day(now)
    if row:
        shifts, ok, read_at = json.loads(row[0]), bool(row[1]), row[2]
        stale = (day >= today and now - read_at > CAL_FRESH_HOURS * 3600) or \
                (not ok and now - read_at > CAL_RETRY_MIN * 60)
        if not stale:
            return [tuple(x) for x in shifts], ok
    d = datetime.fromisoformat(day).replace(tzinfo=NY)
    try:
        events = CALENDAR(d.isoformat(), (d + timedelta(days=1)).isoformat())
        shifts, ok, note = [s for s in _parse_shifts(events) if _day(s[0]) == day], True, None
    except Exception as e:  # noqa: BLE001  (calendar down or signed out: "other", say why, try again later)
        shifts, ok, note = [], False, "calendar not readable (%s)" % (getattr(e, "code", None) or type(e).__name__)
    con.execute("insert or replace into reading_shifts values(?,?,?,?,?)",
                (day, json.dumps(shifts), int(ok), now, note))
    return shifts, ok


def situation(con, at, now=None, tune=None):
    """7.2: which situation a message at `at` is in. Reads his calendar for that day and the day before."""
    now = time.time() if now is None else now
    import rivia_toggles as toggles
    if not toggles.runs("l7.2"):
        return "other"                   # 7.2 switched off: no calendar read, every message counts as "other"
    t = _tune(tune)
    day = _day(at)
    prev = (datetime.fromisoformat(day) - timedelta(days=1)).date().isoformat()
    today, ok1 = shifts_for(con, day, now)
    yday, ok2 = shifts_for(con, prev, now)
    if not (ok1 and ok2):
        return "other"
    window = t["after_shift_hours"] * 3600
    for s, e in today + yday:
        if s <= at < e:
            return "other"               # during a shift
    ended = [e for s, e in today + yday if e <= at]
    if ended and at - max(ended) < window:
        return "after_shift"
    if any(s > at for s, e in today):
        return "before_shift"
    if not today:
        return "day_off"
    return "other"                       # a shift day, after the after-shift window


# ---------- storing a message ----------

def _num(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


PAST_TRUST_S = 4 * 86400      # 4 days in the past (outbox resends up to 3 days)
FUTURE_TRUST_S = 5 * 60       # 5 minutes in the future
RESEND_STATUSES = ("waiting", "ok", "off", "no_key", "at_limit", "unusable", "failed")


def trust_ms(v, now):
    """Parse an app timestamp (milliseconds). Trusted when at most 4 days in the past and at most 5 minutes in
    the future; otherwise returns None (treated as missing)."""
    if not _num(v):
        return None
    s = float(v) / 1000.0
    return s if now - PAST_TRUST_S <= s <= now + FUTURE_TRUST_S else None


def when_sent(body, now):
    """The app's sent_at / reply_at (milliseconds). Trusted when at most 4 days in the past and at most 5 minutes in
    the future; otherwise treated as missing (sent_at falls back to now, reply_at to None)."""
    at = trust_ms(body.get("sent_at"), now)
    return (at if at is not None else now), trust_ms(body.get("reply_at"), now)


def text_hash(text):
    """SHA-256 hex digest of a message's text, for spotting resends without storing the words."""
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def resend_status(body, con=None):
    """The stored flash_status when message_id is already stored with the same words and its Flash read is done or
    under way, else None."""
    if not isinstance(body, dict):
        return None
    mid, text = body.get("message_id"), body.get("text")
    if not isinstance(mid, str) or not mid or len(mid) > 80 or not isinstance(text, str) or not text.strip():
        return None
    h = text_hash(text)
    con, own = _open(con)
    try:
        prepare(con)
        r = con.execute("select text_hash, flash_status from reading_messages where message_id = ?", (mid,)).fetchone()
        if r and r[0] == h and r[1] in RESEND_STATUSES:
            return r[1]
        return None
    finally:
        if own:
            con.close()


def take(body, con=None, now=None, tune=None, lex=None):
    """Read a words copy for Step 7. Returns the numeric row for Flash, or None when there's nothing to read."""
    import rivia_checkin_proof as proof
    import rivia_toggles as toggles

    now = time.time() if now is None else now
    if not isinstance(body, dict) or proof.is_private(body) or not toggles.runs("l7"):
        return None
    if body.get("channel") == "voice" and body.get("partial") is True:
        return None
    mid, text = body.get("message_id"), body.get("text")
    if not isinstance(mid, str) or not mid or len(mid) > 80 or not isinstance(text, str) or not text.strip():
        return None
    t = _tune(tune)
    h = text_hash(text)
    con, own = _open(con)
    try:
        prepare(con)
        old = con.execute("select at, text_hash, flash_status from reading_messages where message_id = ?",
                          (mid,)).fetchone()
        if old and old[1] == h and old[2] in RESEND_STATUSES:
            return message(con, mid)
        at, reply_at = when_sent(body, now)
        if old:
            at = old[0]                  # an edit is sent again with the same id: keep when it was first sent
        matches = [] if body.get("channel", "text") == "text" and toggles.runs("l7.8") else None
        f = facts(text, at=at, reply_at=reply_at, tune=t, lex=lex, matches=matches)
        sit = situation(con, at, now, tune=t)
        flash = "waiting" if t.get("flash_on", 1) else "off"
        con.execute("insert or replace into reading_messages(message_id, at, day, situation, words, gap_min, terse, "
                    "correction, lex_v, lex_a, lex_d, lex_matched, flash_status, personal, said, received, text_hash) "
                    "values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (mid, at, _day(at), sit, f["words"], f["gap_min"], f["terse"], f["correction"], f["lex_v"],
                     f["lex_a"], f["lex_d"], f["lex_matched"], flash, f["personal"], f["said"], now, h))
        cutoff = now - t["keep_days"] * 86400
        con.execute("delete from reading_messages where at < ?", (cutoff,))
        try:
            proof.keep_message(con, mid, at, h, text, matches, now, cutoff)
        except (OSError, sqlite3.Error):
            pass  # The private store being unavailable must not stop the numeric reading.
        con.execute("delete from reading_log where at < ?", (now - t["keep_days"] * 86400,))
        _apply_tint(con, mid, now, t)
        if toggles.runs("l7.8"):         # 7.8 switched off: no answer read, nothing judged, no question logged
            answer_last_ask(con, text, at, now, mid)
            judge(con, now=now, tune=t, message_id=mid)
        return message(con, mid)
    finally:
        if own:
            con.close()


def store_flash(con, message_id, vad, status, other_reading=None, now=None, tune=None):
    """The Flash read's scores for one message (rivia_reading_flash). Then the read is judged again."""
    prepare(con)
    vad = vad or {}
    con.execute("update reading_messages set tinted_v = case when ? = 'ok' then null else tinted_v end, "
                "flash_v = ?, flash_a = ?, flash_d = ?, flash_status = ?, "
                "other_reading = case when personal = 1 then ? else null end where message_id = ?",
                (status, vad.get("v"), vad.get("a"), vad.get("d"), status,
                 None if other_reading is None else int(bool(other_reading)), message_id))
    if status == "ok":
        _apply_tint(con, message_id, time.time() if now is None else now, tune)
        judge(con, now=now, tune=tune, message_id=message_id)
    return message(con, message_id)


COLS = ("message_id", "at", "day", "situation", "words", "gap_min", "terse", "correction", "lex_v", "lex_a", "lex_d",
        "lex_matched", "flash_v", "flash_a", "flash_d", "flash_status", "personal", "other_reading", "said", "tinted_v")


def message(con, message_id, *, with_hash=False):
    cols = (*COLS, "text_hash") if with_hash else COLS
    r = con.execute("select %s from reading_messages where message_id = ?" % ", ".join(cols),
                    (message_id,)).fetchone()
    return dict(zip(cols, r)) if r else None


def messages(con, since, *, with_hash=False):
    cols = (*COLS, "text_hash") if with_hash else COLS
    return [dict(zip(cols, r)) for r in con.execute("select %s from reading_messages where at >= ? order by at"
                                                   % ", ".join(cols), (since,))]


def mood_of(m, *, raw=False):
    """His V and A for one message: Flash and the word list averaged when both are there, else whichever is."""
    out = {}
    for ax, lk, fk in (("valence", "lex_v", "flash_v"), ("arousal", "lex_a", "flash_a")):
        xs = [m[k] for k in (lk, fk) if m.get(k) is not None]
        out[ax] = round(sum(xs) / len(xs), 4) if xs else None
    if not raw and m.get("tinted_v") is not None:
        import rivia_toggles as toggles
        if toggles.runs("l7.10"):
            out["valence"] = m["tinted_v"]
    return out


def mixed(m, tune=None):
    """True when the word list and Flash point opposite ways on how pleasant the message reads, or the message is
    clipped but reads upbeat."""
    t = _tune(tune)
    lv, fv = m.get("lex_v"), m.get("flash_v")
    if lv is not None and fv is not None and abs(fv) >= t["mixed_flash_min"] and abs(lv) >= 0.05 and lv * fv < 0:
        return True
    v = mood_of(m, raw=True)["valence"]
    return bool(m.get("terse")) and v is not None and v >= t["mixed_flash_min"]


def _confidence(m, tune):
    # 1.0 for his own report or two clear scores, 0.5 for one clear score, 0.25 for one ambiguity flag, 0.0 for both.
    if m.get("said"):
        return 1.0
    flags = int(mixed(m, tune)) + int(bool(m.get("other_reading")))
    if flags:
        return LOW_CONFIDENCE * (2 - flags) / 2
    return 1.0 if m.get("lex_v") is not None and m.get("flash_v") is not None else LOW_CONFIDENCE


def _apply_tint(con, mid, now, tune):
    """Tint once per new score, never when displaying a read or learning his normal."""
    import rivia_toggles as toggles
    m = message(con, mid)
    if not m or not toggles.runs("l7.10"):
        return
    before = mood_of(m, raw=True)["valence"]
    confidence = _confidence(m, tune)
    if before is None or confidence >= LOW_CONFIDENCE:
        return

    import rivia_emotion as emotion
    import rivia_store as store
    # Passing a read-only connection avoids creating or migrating emotion.db.
    try:
        db = sqlite3.connect(Path(store.db_path("emotion")).resolve().as_uri() + "?mode=ro", uri=True)
        try:
            mood = emotion.read(db, layer="mood")["v"]
        finally:
            db.close()
    except (sqlite3.Error, emotion.EmotionError):
        return
    limit = TINT_MAX * (1 - confidence / LOW_CONFIDENCE)
    after = max(before - limit, min(before + limit, mood))
    if before * after < 0:
        after = 0.0
    tint = after - before
    if not tint:
        return
    reading_id = con.execute("select rowid from reading_messages where message_id = ?", (mid,)).fetchone()[0]
    con.execute("update reading_messages set tinted_v = ? where message_id = ?", (after, mid))
    _log(con, "tint", now, {"reading_id": reading_id, "confidence": confidence, "mood_valence": mood,
                            "before": before, "after": after, "tint": tint})


def value(m, measure):
    if measure in ("valence", "arousal"):
        return mood_of(m, raw=True)[measure]
    return m.get(measure)


# ---------- 7.3 his normal ----------

def _spread(xs):
    med = statistics.median(xs)
    return med, 1.4826 * statistics.median([abs(x - med) for x in xs])


def normal(msgs, measure, tune=None):
    """His normal for one measure from `msgs` (one situation): middle value and usual swing. None until enough."""
    t = _tune(tune)
    spec = MEASURES[measure]
    xs = [value(m, measure) for m in msgs]
    xs = [x for x in xs if x is not None]
    if len(xs) < t["min_messages"]:
        return {"enough": False, "count": len(xs), "need": t["min_messages"]}
    if spec["kind"] == "rate":
        p = sum(xs) / len(xs)
        return {"enough": True, "count": len(xs), "middle": round(p, 4), "rate": round(p, 4)}
    ys = [math.log(max(x, 0.05)) for x in xs] if spec["kind"] == "log" else xs
    med, sp = _spread(ys)
    return {"enough": True, "count": len(xs), "middle": round(math.exp(med) if spec["kind"] == "log" else med, 4),
            "center": med, "swing": max(sp, spec["floor"])}


def normals(con, now=None, tune=None):
    """7.3 for every situation and measure."""
    now = time.time() if now is None else now
    t = _tune(tune)
    msgs = messages(con, now - t["keep_days"] * 86400)
    out = {}
    for s in SITUATIONS:
        mine = [m for m in msgs if m["situation"] == s]
        out[s] = {"messages": len(mine), "measures": {k: normal(mine, k, t) for k in MEASURES}}
    return out


# ---------- 7.4 how far off ----------

def _measured(m, measure):
    return mood_of(m)["valence"] if measure == "valence" else value(m, measure)


def _run_value(xs, kind):
    if kind == "rate":
        return sum(xs) / len(xs)
    if kind == "log":
        return math.exp(statistics.median(math.log(max(x, 0.05)) for x in xs))
    return statistics.median(xs)


def distance(run, norm, measure):
    """How far the last few messages are from his normal, in his usual swings. None if no normal or no data."""
    xs = [_measured(m, measure) for m in run]
    return _distance([x for x in xs if x is not None], norm, measure)


def _distance(xs, norm, measure):
    if not norm.get("enough") or not xs:
        return None
    spec = MEASURES[measure]
    if spec["kind"] == "rate":
        p = norm["rate"]
        swing = max(math.sqrt(p * (1 - p) / len(xs)), spec["floor"])
        return (sum(xs) / len(xs) - p) / swing
    ys = [math.log(max(x, 0.05)) for x in xs] if spec["kind"] == "log" else xs
    return (statistics.median(ys) - norm["center"]) / norm["swing"]


def zone(d, tune=None):
    t = _tune(tune)
    if d is None:
        return "no_data"
    return "well_off" if abs(d) >= t["well_off"] else "bit_off" if abs(d) >= t["bit_off"] else "normal"


def current_run(con, now, tune=None):
    t = _tune(tune)
    msgs = messages(con, now - t["run_hours"] * 3600, with_hash=True)
    return [m for m in msgs if m["at"] <= now][-int(t["run_size"]):]


def read_now(con, now=None, tune=None):
    """7.4: his last few messages against his normal in the situation he's in now."""
    now = time.time() if now is None else now
    t = _tune(tune)
    return _read_run(con, now, t)[0]


def _read_run(con, now, t):
    run = current_run(con, now, t)
    if not run:
        return None, {}, {}
    sit = run[-1]["situation"]
    run = [m for m in run if m["situation"] == sit]
    norms = normals(con, now, t)[sit]["measures"]
    out = {}
    samples = {}
    for k in MEASURES:
        pairs = [(m, _measured(m, k)) for m in run]
        samples[k] = [(m, x) for m, x in pairs if x is not None]
        d = _distance([x for _, x in samples[k]], norms[k], k)
        out[k] = {"zone": zone(d, t), "distance": None if d is None else round(d, 2),
                  "direction": None if d is None or abs(d) < t["bit_off"] else ("up" if d > 0 else "down")}
    return ({"at": run[-1]["at"], "situation": sit, "messages": len(run), "measures": out,
             "enough": any(n.get("enough") for n in norms.values())}, samples, norms)


# ---------- 7.7 pattern guesses ----------

def _middle(xs, kind):
    xs = [x for x in xs if x is not None]
    if not xs:
        return None
    return sum(xs) / len(xs) if kind == "rate" else statistics.median(xs)


def _differs(a, b, spec, diff):
    """Direction ("up"/"down") if a differs from b by enough, else None. Relative for length and speed, a share
    for rates, a step on the -1..+1 scale for V and A."""
    if a is None or b is None:
        return None
    if spec["kind"] in ("num", "log") and spec["unit"] not in ("-1 to +1",):
        if b <= 0:
            return None
        r = (a - b) / b
        return ("up" if r > 0 else "down") if abs(r) >= diff else None
    step = diff / 2.0
    return ("up" if a > b else "down") if abs(a - b) >= step else None


def pattern_words(sit, measure, direction, a, b):
    spec = MEASURES[measure]
    when = {"before_shift": "Before HMC shifts", "after_shift": "After HMC shifts", "day_off": "On days off"}[sit]
    if spec["unit"] in ("words", "minutes") and b:
        pct = int(round(abs(a - b) / b * 100 / 10.0) * 10) or 10
        return "%s you're %s, about %d%% %s than other times." % (
            when, spec[direction], pct, {"words": "longer" if direction == "up" else "shorter",
                                         "minutes": "slower" if direction == "up" else "quicker"}[spec["unit"]])
    return "%s you're %s than other times." % (when, spec[direction])


def find_patterns(con, now=None, tune=None):
    """7.7: repeats worth showing Jordan as guesses. A guess needs enough messages on both sides and the same lean
    on enough separate days. Guesses are saved as "proposed"; a decided one (confirmed or rejected) is never
    changed by code, only its numbers are refreshed."""
    now = time.time() if now is None else now
    t = _tune(tune)
    import rivia_toggles as toggles
    if not toggles.runs("l7.7"):
        return []                        # 7.7 switched off: no new guesses; saved ones stay as they are
    prepare(con)
    msgs = messages(con, now - t["keep_days"] * 86400)
    found = []
    for sit in ("before_shift", "after_shift", "day_off"):
        mine = [m for m in msgs if m["situation"] == sit]
        rest = [m for m in msgs if m["situation"] != sit]
        if len(mine) < t["min_messages"] or len(rest) < t["min_messages"]:
            continue
        for k, spec in MEASURES.items():
            a = _middle([value(m, k) for m in mine], spec["kind"])
            b = _middle([value(m, k) for m in rest], spec["kind"])
            direction = _differs(a, b, spec, t["pattern_diff"])
            if not direction:
                continue
            days = {}
            for m in mine:
                days.setdefault(m["day"], []).append(value(m, k))
            seen = sum(1 for xs in days.values() if _differs(_middle(xs, spec["kind"]), b, spec,
                                                               t["pattern_diff"] / 2.0) == direction)
            if seen < t["pattern_days"]:
                continue
            words = pattern_words(sit, k, direction, a, b)
            size = round(a - b, 4)
            cur = con.execute("select id, state from reading_patterns where situation = ? and measure = ? and "
                              "direction = ?", (sit, k, direction)).fetchone()
            if cur:
                con.execute("update reading_patterns set words = ?, size = ?, days_seen = ?, updated_at = ? "
                            "where id = ?", (words, size, seen, now, cur[0]))
            else:
                con.execute("insert into reading_patterns(situation, measure, direction, state, words, size, "
                            "days_seen, found_at, updated_at) values(?,?,?,?,?,?,?,?,?)",
                            (sit, k, direction, "proposed", words, size, seen, now, now))
            found.append({"situation": sit, "measure": k, "direction": direction, "words": words})
    return found


PCOLS = ("id", "situation", "measure", "direction", "state", "words", "size", "days_seen", "found_at", "updated_at",
         "decided_by", "decided_at", "note")


def patterns(con, state=None):
    prepare(con)
    q = "select %s from reading_patterns" % ", ".join(PCOLS)
    rows = con.execute(q + (" where state = ?" if state else "") + " order by id",
                       (state,) if state else ()).fetchall()
    return [dict(zip(PCOLS, r)) for r in rows]


def decide_pattern(con, pattern_id, confirm, *, door, note=None, now=None):
    """Jordan confirms or rejects a guess, from the app. Only his button. Rivia can't."""
    now = time.time() if now is None else now
    if door not in DECIDE_DOORS:
        raise ReadingError("not_allowed", "only your app's button can confirm or reject a pattern")
    if isinstance(pattern_id, bool) or not isinstance(pattern_id, int):
        raise ReadingError("bad_value", "id must be a pattern's number")
    if not isinstance(confirm, bool):
        raise ReadingError("bad_value", "confirm must be true or false")
    if note is not None and (not isinstance(note, str) or len(note) > NOTE_MAX):
        raise ReadingError("bad_value", "note must be text up to %d characters" % NOTE_MAX)
    prepare(con)
    if not con.execute("select 1 from reading_patterns where id = ?", (pattern_id,)).fetchone():
        raise ReadingError("unknown", "there's no pattern %d" % pattern_id)
    con.execute("update reading_patterns set state = ?, decided_by = ?, decided_at = ?, note = ? where id = ?",
                ("confirmed" if confirm else "rejected", door, now, (note or "").strip() or None, pattern_id))
    return next(p for p in patterns(con) if p["id"] == pattern_id)


# ---------- 7.8 fitting a pattern he confirmed ----------

def _fit(confirmed, sit):
    """The one line for the patterns he confirmed in this situation, or "". When he confirmed both directions of one
    measure, his newest answer counts."""
    newest = {}
    for p in sorted(confirmed, key=lambda p: (p["decided_at"] or 0, p["id"])):
        if p["situation"] == sit:
            newest[p["measure"]] = p["direction"]
    for measure, direction, what, do in ADJUST:
        if sit in ADJUST_WHEN and newest.get(measure) == direction:
            return "%s normal for him right now, %s. %s without mentioning it." % (what, ADJUST_WHEN[sit], do)
    return ""


def adjust_line(con=None, now=None):
    """7.8: at most one short line for her next reply when a pattern he confirmed is happening now: it's normal for him,
    match it, don't mention it. "" when 7.8 or Layer 7 is off, when his last message isn't recent or was in another
    situation, and on any error. Reads only."""
    now = time.time() if now is None else now
    try:
        import rivia_toggles as toggles
        if not toggles.runs("l7.8"):
            return ""
        con, own = _open(con)
        try:
            prepare(con)
            r = con.execute("select at, situation from reading_messages order by at desc limit 1").fetchone()
            if not r or now - r[0] > ADJUST_FRESH_S:
                return ""
            return _fit(patterns(con, "confirmed"), r[1])
        finally:
            if own:
                con.close()
    except Exception as e:  # noqa: BLE001  (never in the way of a reply)
        print("rivia: no line for a confirmed pattern (%s)" % type(e).__name__, file=sys.stderr)
        return ""


# ---------- 7.8 ask or not ----------

def _log(con, kind, at, row, situation=None, topic=None):
    assert kind in LOG_KINDS
    con.execute("insert into reading_log(at, day, kind, situation, topic, row) values(?,?,?,?,?,?)",
                (at, _day(at), kind, situation, topic, json.dumps(row, sort_keys=True)))


def log_rows(con, since, kinds=None):
    prepare(con)
    rows = con.execute("select id, at, kind, situation, topic, row from reading_log where at >= ? order by id",
                       (since,)).fetchall()
    out = [{"id": i, "at": a, "kind": k, "situation": s, "topic": tp, **json.loads(r)} for i, a, k, s, tp, r in rows]
    return [r for r in out if kinds is None or r["kind"] in kinds]


def _asks(topic):
    """What a topic's question says: a day off and "other" both say "today", so those two ask the same."""
    sit, _, what = (topic or "").partition(":")
    return WHEN.get(sit), what


def shelved(con, topic, now, tune=None):
    t = _tune(tune)
    since = now - t["shelve_days"] * 86400
    return any(_asks(r["topic"]) == _asks(topic) and r.get("answer") == "brushed_off"
               for r in log_rows(con, since, ("answer",)))


def answered_today(con, topic, now):
    """He already said yes or no to this question today."""
    return any(_asks(r["topic"]) == _asks(topic) and r.get("answer") in ("yes", "no") and _day(r["at"]) == _day(now)
               for r in log_rows(con, now - 2 * 86400, ("answer",)))


# A 7.8 question lives in two places: its would_ask row here, and its item in her talk queue (rivia_speak), which is
# linked by source_id "<topic>:<time>". Only the queue knows whether she ever said it.

def _question_id(topic, at):
    return "%s:%d" % (topic, int(at))


def _is_question(source_id):
    """True for a 7.8 question's talk item. Other lines share the source 'checkin' (agent jobs) and are never one."""
    return isinstance(source_id, str) and source_id.split(":", 1)[0] in SITUATIONS


def switched_off(source_id):
    """True for a 7.8 question that waited when 7.8 or Layer 7 was switched off: it's dropped for good, also when the
    switch is on again by now (the switches' own log says when it was off). Never raises."""
    if not _is_question(source_id):
        return False
    import rivia_toggles as toggles
    if not toggles.runs("l7.8"):
        return True
    try:
        with open(toggles.log_path()) as f:
            changes = f.readlines()
    except (OSError, ValueError):        # no switch was ever changed, or the log can't be read
        return False
    for line in changes:
        try:
            r = json.loads(line)
            if r["at"] >= int(source_id.rpartition(":")[2]) and any(
                    c["what"] in ("l7", "l7.8") and c["new"] is False for c in r["changes"]):
                return True
        except (ValueError, KeyError, TypeError):      # a damaged line says nothing
            pass
    return False


def _talk_items():
    """{source_id: (status, told_at)} of the 7.8 questions in her talk queue. Never raises."""
    try:
        import rivia_speak as speak
        return {sid: ("dropped", None) if st[0] == "waiting" and switched_off(sid) else st
                for sid, st in speak.item_states("checkin").items() if _is_question(sid)}
    except Exception as e:  # noqa: BLE001  (the queue being unreadable must never break reading)
        print("rivia: talk queue unreadable, so no question counts as asked (%s)" % type(e).__name__, file=sys.stderr)
        return {}


def asked(con, since):
    """The questions she really asked since `since`, oldest first: would_ask rows whose own talk item was told, each
    with "asked_at". One still waiting, dropped or never queued isn't here."""
    out = []
    for sid, (status, told_at) in _talk_items().items():
        topic, _, t = sid.rpartition(":")
        if status != "told" or told_at is None or told_at < since or not t.isdigit():
            continue
        r = con.execute("select id, at, situation, topic from reading_log where kind = 'would_ask' and topic = ? and "
                        "at >= ? and at < ? order by id limit 1", (topic, int(t), int(t) + 1)).fetchone()
        if r:
            out.append({"id": r[0], "at": r[1], "situation": r[2], "topic": r[3], "asked_at": told_at})
    return sorted(out, key=lambda r: (r["asked_at"], r["id"]))


def asks_today(con, now):
    """Questions that count toward today's limit: each one 7.8 came up with today, and each one from an earlier day
    that she only got to ask today."""
    day = _day(now)
    today = sum(1 for r in log_rows(con, now - 86400, ("would_ask",)) if _day(r["at"]) == day)
    return today + sum(1 for r in asked(con, now - 86400) if _day(r["asked_at"]) == day and _day(r["at"]) != day)


_TRIGGER_WHY = {
    "little_data": "little baseline data yet",
    "mixed_signals": "mixed tone signals",
    "other_reading": "possible second reading",
    "only_a_bit_off": "only a bit off normal",
    "not_confirmed": "not a confirmed pattern",
}


def _checkin_why(sit, measure, direction, triggers, off):
    """One-line plain reason (<=200 chars) for why 7.8 decided to ask. Never empty or generic."""
    spec = MEASURES.get(measure)
    obs = spec.get(direction) if spec else None
    when = WHEN.get(sit)
    if not obs or not when:
        return ""
    reasons = []
    off_info = (off or {}).get(measure)
    if off_info and off_info.get("zone") == "well_off":
        reasons.append("well off normal")
    elif off_info and off_info.get("zone") == "bit_off":
        reasons.append("a bit off normal")
    for tr in triggers or ():
        if tr == "only_a_bit_off" and "a bit off normal" in reasons:
            continue
        phrase = _TRIGGER_WHY.get(tr)
        if phrase and phrase not in reasons:
            reasons.append(phrase)
    if not reasons:
        return ""
    head = obs[0].upper() + obs[1:]
    text = "%s %s: %s." % (head, when, ", ".join(reasons))
    return " ".join(text.split())[:200]


def _enqueue_checkin(q, sit, measure, direction, triggers, off, now, topic_key):
    """Enqueue at most one waiting check-in topic when 7.8 decides to ask. Never raises."""
    try:
        import rivia_toggles as toggles
        if not toggles.runs("l7.8"):
            return False
        topic = " ".join((q or "").split())[:120]
        why = _checkin_why(sit, measure, direction, triggers, off)
        if not topic or not why:
            return False
        source_id = _question_id(topic_key, now)
        import rivia_routines as routines
        import rivia_speak as speak
        db = routines._open_rw()
        try:
            db.execute(speak.SCHEMA)
            db.execute("begin immediate")
            try:
                # One open question at a time: a held (ignored) one still counts until Jordan asks.
                waiting = [sid for (sid,) in db.execute("select source_id from talk_queue where source = 'checkin' "
                                                        "and status = 'waiting'") if _is_question(sid)]
                gone = [sid for sid in waiting if switched_off(sid)]
                speak.drop_waiting(source="checkin", source_ids=gone, con=db)
                if len(waiting) > len(gone):
                    db.execute("commit")
                    return False
                speak.enqueue(
                    topic=topic,
                    why=why,
                    source="checkin",
                    source_id=source_id,
                    now=now,
                    con=db,
                )
                db.execute("commit")
                return True
            except Exception:
                if db.in_transaction:
                    db.execute("rollback")
                raise
        finally:
            db.close()
    except Exception as e:  # noqa: BLE001  (enqueue failure must never break reading)
        print("rivia: check-in topic enqueue failed (%s: %s)" % (type(e).__name__, e), file=sys.stderr)
        return False


def question(sit, measure, direction):
    """Observation, not diagnosis: what she saw, then whether she's reading it right. Never names a feeling."""
    return "You've been %s than usual %s. Am I reading that right?" % (MEASURES[measure][direction], WHEN[sit])


def judge(con, now=None, tune=None, message_id=None):
    """7.8: code decides, from objective signals, whether to do nothing, ask, or quietly adjust. Logs it. A question
    goes in her talk queue, one at a time; she asks it when she next gets to speak up."""
    now = time.time() if now is None else now
    t = _tune(tune)
    prepare(con)
    last = message(con, message_id, with_hash=True) if message_id else None
    rn, samples, norms = _read_run(con, now, t)
    if rn is None:
        return None
    sit = rn["situation"]
    off = {k: v for k, v in rn["measures"].items() if v["zone"] in ("bit_off", "well_off")}
    confirmed = [p for p in patterns(con, "confirmed") if p["situation"] == sit]
    triggers = []
    if last and last.get("said"):
        # He told her. That's the answer key, not a reason to ask: log it as a check on the read.
        lab = last["said"]
        v = rn["measures"]["valence"]
        agree = None
        if v["direction"] == "down":
            agree = lab in SAID_LOW
        elif v["direction"] == "up":
            agree = lab in SAID_HIGH
        elif v["zone"] == "normal":
            agree = lab in ("fine",)
        _log(con, "check", now, {"said": lab, "read": {k: x["zone"] for k, x in rn["measures"].items()},
                                 "agree": agree, "note": "you said how you are; she wouldn't ask"}, sit)
        return {"zone": "told", "said": lab}
    if not rn["enough"]:
        triggers.append("little_data")
    if last and mixed(last, t):
        triggers.append("mixed_signals")
    if last and last.get("other_reading"):
        triggers.append("other_reading")
    if off and all(v["zone"] == "bit_off" for v in off.values()):
        triggers.append("only_a_bit_off")
    explained = {(p["measure"], p["direction"]) for p in confirmed}
    if off and any((k, v["direction"]) not in explained for k, v in off.items()):
        triggers.append("not_confirmed")

    strong = False
    if last and not rn["enough"]:
        v = mood_of(last)["valence"]
        strong = v is not None and v <= -t["strong_valence"]
    if confirmed:
        line = _fit(confirmed, sit)
        _log(con, "would_adjust", now, {"patterns": [p["words"] for p in confirmed], "line": line, "note":
                                        "her next reply is told to fit this, without saying so" if line else
                                        "nothing to fit: she never matches how his words read"}, sit)
    if not off and not strong and "other_reading" not in triggers and "mixed_signals" not in triggers:
        _log(con, "read", now, {"zone": "weak", "read": rn, "triggers": triggers}, sit)
        return {"zone": "weak", "triggers": triggers}
    if off and not triggers:
        _log(con, "read", now, {"zone": "confirmed", "read": rn}, sit)
        return {"zone": "confirmed"}
    # Ambiguous: a question. Pick what to ask about: the furthest-off measure, else his mood words.
    if off:
        k = max(off, key=lambda x: abs(off[x]["distance"]))
        d = off[k]["direction"]
        measured = samples[k]
    else:
        v = mood_of(last or {})["valence"]
        k, d = "valence", "down" if v is not None and v < 0 else "up"
        # With no off-normal run, the question uses the triggering message's valence alone.
        measured = [(last, v)] if last and v is not None else []
    topic = "%s:%s:%s" % (sit, k, d)
    q = question(sit, k, d)
    if last and (any(r.get("message_id") == message_id
                     for r in log_rows(con, last["at"] - FUTURE_TRUST_S, ("would_ask",)))
                 or any(_asks(r["topic"]) == _asks(topic) for r in asked(con, last["at"]))):
        # Judged before and after its quick read, and again when he edits it: still one question, counted once. And none
        # when she asked him the same after he sent this: his next message is the answer to that.
        return {"zone": "ambiguous", "asked": False, "why": "this message has had its question"}
    away = ("you brushed this off within %g days" % t["shelve_days"] if shelved(con, topic, now, t) else
            "you answered this today" if answered_today(con, topic, now) else None)
    if away:
        _log(con, "skip_ask", now, {"why": away, "question": q, "triggers": triggers}, sit, topic)
        return {"zone": "ambiguous", "asked": False, "why": "shelved"}
    if asks_today(con, now) >= t["asks_per_day"]:
        _log(con, "skip_ask", now, {"why": "today's %d questions are used up" % t["asks_per_day"],
                                    "question": q, "triggers": triggers}, sit, topic)
        return {"zone": "ambiguous", "asked": False, "why": "cap"}
    _log(con, "would_ask", now, {"question": q, "triggers": triggers, "read": rn, "message_id": message_id,
                                 "note": "goes in her talk queue; asked only once she has said it"}, sit, topic)
    if _enqueue_checkin(q, sit, k, d, triggers, off, now, topic):
        import rivia_checkin_proof as proof

        if measured:
            spec = MEASURES[k]
            summary = {"measure": k, "measured": spec["words"], "unit": spec["unit"], "direction": d,
                       "situation": sit, "usual": norms[k].get("middle"),
                       "observed": round(_run_value([x for _, x in measured], spec["kind"]), 4)}
            try:
                proof.keep_checkin(con, _question_id(topic, now), now, summary, measured)
            except (OSError, sqlite3.Error):
                pass
    return {"zone": "ambiguous", "asked": True, "question": q, "triggers": triggers}


def read_answer(text):
    """His reply to a question she asked: yes, no, brushed_off, or None (can't tell)."""
    t = _clean(text)
    if any(re.search(p, t) for p in BRUSH):
        return "brushed_off"
    if any(re.search(p, t) for p in YES):
        return "yes"
    if any(re.search(p, t) for p in NO):
        return "no"
    return None


def answer_last_ask(con, text, at, now, message_id=None):
    """His next message within ANSWER_HOURS of a question she really asked is read as the answer and logged. It only keeps
    that same question away: a brush-off for some days (shelved), a yes or no for that day (answered_today). An edit of the
    message that answered (the same `at`) replaces what the old words said."""
    asks = [r for r in asked(con, at - ANSWER_HOURS * 3600) if r["asked_at"] < at]
    if not asks:
        return None
    last = asks[-1]
    if con.execute("select 1 from reading_messages where at > ? and at < ? and message_id is not ?",
                   (last["asked_at"], at, message_id)).fetchone():
        return None                      # he has said something else since she asked: this isn't the answer
    for r in log_rows(con, last["asked_at"], ("answer",)):
        if r.get("ask_id") == last["id"]:
            if r.get("said_at") != at:
                return None
            con.execute("delete from reading_log where id = ?", (r["id"],))
    ans = read_answer(text)
    if ans is None:
        return None
    _log(con, "answer", now, {"ask_id": last["id"], "answer": ans, "said_at": at}, last["situation"], last["topic"])
    return ans


# ---------- what the Layer 7 card and `rivia reading` show ----------

def _open(con):
    if con is not None:
        return con, False
    import rivia_normal as normal_db
    return normal_db.db_open(), True


def checkin_evidence(measure=None, *, now=None):
    """Read proof for the latest delivered Layer 7 question, with a waiting question as fallback."""
    from contextlib import closing

    import rivia_checkin_proof as proof
    from rivia_store import db_path

    now = time.time() if now is None else now
    measure = measure.strip().lower() if measure else None
    candidates = []
    for sid, (status, told_at) in _talk_items().items():
        parts = sid.split(":")
        if (status in ("waiting", "told") and len(parts) == 4 and parts[3].isdigit()
                and (measure is None or measure == parts[1]) and not switched_off(sid)):
            at = int(parts[3])
            if at > now - proof.KEEP_S:
                candidates.append((status == "told", told_at if told_at is not None else at, at, sid))
    body = Path(db_path("body")).absolute()
    try:
        with closing(sqlite3.connect(body.as_uri() + "?mode=ro", uri=True)) as con:
            return proof.evidence(con, (sid for _, _, _, sid in sorted(candidates, reverse=True)), now)
    except sqlite3.Error:
        return dict(proof.NO_RECORD)


ASK_STATES = {"asked": "she asked you this", "waiting": "waiting for a good moment to ask",
              "not_asked": "she never got to ask this"}


def _asks_view(log, items):
    """The would_ask rows with what really happened to each question ("sent", "asked_at", "state", "note"), whatever an
    older row says about itself. The state also rides in "triggers": the phone's reading client passes only a question's
    time, words and triggers on to the card. The same question twice within two minutes shows as one."""
    out = []
    for r in log:
        if r["kind"] != "would_ask" or not r.get("question"):
            continue
        status, told_at = items.get(_question_id(r["topic"], r["at"]), (None, None))
        state = "asked" if status == "told" else "waiting" if status == "waiting" else "not_asked"
        row = {**r, "sent": state == "asked", "asked_at": told_at if state == "asked" else None, "state": state,
               "note": ASK_STATES[state], "triggers": [*(r.get("triggers") or []), state]}
        if out and out[-1]["question"] == r["question"] and r["at"] - out[-1]["at"] <= 120:
            if out[-1]["state"] == "not_asked":
                out[-1] = row
            continue
        out.append(row)
    return out


def view(con=None, now=None, tune=None):
    """Everything the Layer 7 card shows. Numbers and code's own sentences only; none of his text."""
    now = time.time() if now is None else now
    t = _tune(tune)
    con, own = _open(con)
    try:
        prepare(con)
        found = find_patterns(con, now, t)
        norms = normals(con, now, t)
        rn = read_now(con, now, t)
        msgs = messages(con, now - 14 * 86400)
        log = log_rows(con, now - 14 * 86400)
        pats = patterns(con)
        flash_today = [m for m in msgs if m["day"] == _day(now)]
        cal = con.execute("select day, ok, note from reading_shifts order by day desc limit 1").fetchone()
    finally:
        if own:
            con.close()
    _, lex_problem = lexicon()
    checks = [r for r in log if r["kind"] == "check"]
    return {
        "ok": True, "layer": 7, "shadow": False,
        "note": None if any(n["messages"] for n in norms.values()) else
        "nothing read yet: she reads your typed messages, and none have arrived",
        "situations": [{"id": s, "words": w, "messages": norms[s]["messages"],
                        "enough": any(x.get("enough") for x in norms[s]["measures"].values()),
                        "normal": {k: {"words": MEASURES[k]["words"], "unit": MEASURES[k]["unit"],
                                       "middle": x.get("middle"), "enough": x["enough"], "count": x["count"],
                                       "need": x.get("need")} for k, x in norms[s]["measures"].items()}}
                       for s, w in SITUATIONS.items()],
        "now": rn,
        "patterns": pats, "new_patterns": found,
        "would_ask": _asks_view(log, _talk_items())[-10:],
        "skipped_asks": [r for r in log if r["kind"] == "skip_ask"][-10:],
        "would_adjust": [r for r in log if r["kind"] == "would_adjust" and r.get("line")][-5:],
        "checks": {"total": len(checks), "agree": sum(1 for r in checks if r.get("agree") is True),
                   "disagree": sum(1 for r in checks if r.get("agree") is False), "recent": checks[-10:]},
        "scores": {"word_list": "off" if lex_problem else "on", "word_list_problem": lex_problem,
                   "flash": {"on": bool(t.get("flash_on", 1)),
                             "today": {st: sum(1 for m in flash_today if m["flash_status"] == st)
                                       for st in sorted({m["flash_status"] for m in flash_today})}}},
        "calendar": None if not cal else {"last_day": cal[0], "ok": bool(cal[1]), "note": cal[2]},
        "wording_rules": WORDING_RULES,
        "left_out": ["Mood button: dropped (you, Nov 24).", "Voice scores: not built."],
    }


def main(argv=None):
    v = view()
    print("Step 7: reading you")
    if v["note"]:
        print("  " + v["note"])
    for s in v["situations"]:
        print("  %-14s %3d messages%s" % (s["id"], s["messages"], "" if s["enough"] else " (not enough yet)"))
    print("  word list: %s%s" % (v["scores"]["word_list"], "" if not v["scores"]["word_list_problem"] else
                                 " (" + v["scores"]["word_list_problem"] + ")"))
    print("  Flash read: %s, today %s" % ("on" if v["scores"]["flash"]["on"] else "off", v["scores"]["flash"]["today"]))
    for p in v["patterns"]:
        print("  pattern %d [%s]: %s" % (p["id"], p["state"], p["words"]))
    for r in v["would_ask"][-3:]:
        print("  question (%s): %s" % (r["note"], r["question"]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
