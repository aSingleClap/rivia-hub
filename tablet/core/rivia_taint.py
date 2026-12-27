# rivia_taint.py (core): process-wide 10-minute "after reading outside text" taint state.
#
# Shared across layers so outside text (emails, calendar invites from others, phone notifications)
# guards every acting tool and Rivia's memory for TTL_S (10 minutes):
#   - core/rivia_connectors.py  starts taint on untrusted_output tools or replies with untrusted=True;
#                               forces unlocked connector acting tools to a phone Confirm card.
#   - doors/rivia_registry.py   refuses non-connector acting tools (built-ins, plugs, core.db row tools).
#   - memory/rivia_memory.py    tags her logged replies with after_untrusted + source while tainted;
#                               keeps replies after reading notifications as a short note only.
#   - doors/rivia_connectors_app.py POST /phone/v1/settings/connectors/taint and /phone/v1/turn/notifications_note
#                               start taint from the phone (never clear).
#
# Standard library only. Nothing here touches mood, files, or tokens.
import contextlib
import contextvars
import re
import threading
import time

TTL_S = 10 * 60
DEFAULT_SOURCE = "outside_text"
SOURCE_RE = re.compile(r"^[a-z][a-z0-9_]{1,31}$")

# Testable clock hook (tests may replace rivia_taint.NOW or pass now=... explicitly).
NOW = time.time

_LOCK = threading.Lock()
_NO_MARK = contextvars.ContextVar("rivia_taint_no_mark", default=False)


@contextlib.contextmanager
def no_mark():
    """Inside this block mark() does nothing, in THIS thread/context only (a read for a screen must not start the
    rule). Marks from any other thread always count."""
    tok = _NO_MARK.set(True)
    try:
        yield
    finally:
        _NO_MARK.reset(tok)
_TAINT_AT: float | None = None
_TAINT_SOURCE: str | None = None
_NOTIFICATION_AT: float | None = None


def _now(now=None) -> float:
    return float(NOW()) if now is None else float(now)


def is_valid_source(source) -> bool:
    """True when source is a short lowercase identifier (2-32 letters, digits or underscores)."""
    return isinstance(source, str) and bool(SOURCE_RE.match(source))


def mark(source: str = DEFAULT_SOURCE, *, now=None) -> float:
    """Start (or extend) the process-wide taint window for source. Never shortens an active window."""
    global _TAINT_AT, _TAINT_SOURCE, _NOTIFICATION_AT
    if not is_valid_source(source):
        raise ValueError("bad taint source %r" % (source,))
    ts = _now(now)
    if _NO_MARK.get():
        with _LOCK:
            return _TAINT_AT if _TAINT_AT is not None else ts
    with _LOCK:
        if _TAINT_AT is None or ts >= _TAINT_AT:
            _TAINT_AT = ts
            _TAINT_SOURCE = source
        if source == "notification" and (_NOTIFICATION_AT is None or ts >= _NOTIFICATION_AT):
            _NOTIFICATION_AT = ts
        return _TAINT_AT


def is_tainted(now=None) -> bool:
    """True while within TTL_S (10 min) of outside text being read."""
    with _LOCK:
        taint_at = _TAINT_AT
    if taint_at is None:
        return False
    return _now(now) < (taint_at + TTL_S)


def notified_within(now=None) -> bool:
    """True while within TTL_S (10 min) of a notification being read, whatever source marked last."""
    with _LOCK:
        notif_at = _NOTIFICATION_AT
    if notif_at is None:
        return False
    return _now(now) < (notif_at + TTL_S)


def since(now=None) -> dict | None:
    """Return {'at', 'source', 'expires_at'} while currently tainted at now, else None."""
    with _LOCK:
        taint_at = _TAINT_AT
        taint_source = _TAINT_SOURCE
    if taint_at is None:
        return None
    if _now(now) >= (taint_at + TTL_S):
        return None
    return {
        "at": taint_at,
        "source": taint_source or DEFAULT_SOURCE,
        "expires_at": taint_at + TTL_S,
    }


def clear() -> None:
    """Clear the in-memory taint state (loader reset and tests only; never exposed on any route)."""
    global _TAINT_AT, _TAINT_SOURCE, _NOTIFICATION_AT
    with _LOCK:
        _TAINT_AT = None
        _TAINT_SOURCE = None
        _NOTIFICATION_AT = None


# ---------- T247 A: after outside text, a request waits for Jordan's tap ----------
#
# The rule stays: after outside text nothing acts by itself. What changes: a request is filed and waits for his tap
# instead of being refused. Tools that only file something for him (a research card, an agent job, a hand-off, a goal,
# rule or trigger suggestion) go through and mark what they filed with AFTER_MARK. Tools that change his own lists
# right away (track_promise, close_followup, add_note) run only when he said it himself (said_himself).
import math

AFTER_MARK = "(after reading outside text)"
WAITS_FOR_TAP = frozenset({"research_start", "request_agent_job", "hand_off", "suggest_goal", "suggest_rule",
                           "suggest_trigger", "add_trigger"})
OWN_WORDS_ONLY = frozenset({"track_promise", "close_followup", "add_note", "set_mail_rule"})
OWN_WORDS_SHARE = 2.0 / 3.0
_WORD_RE = re.compile(r"[^\W\d_]+(?:'[^\W\d_]+)?")


def minutes_left(now=None) -> int:
    """Whole minutes left of the outside-text window (rounded up, at least 1 while it lasts); 0 when it is over."""
    info = since(now)
    if info is None:
        return 0
    left = info["expires_at"] - _now(now)
    return max(1, int(math.ceil(left / 60.0 - 1e-9)))


def refused_say(now=None) -> str:
    """The plain refusal while something still can't be done on her own after outside text."""
    n = minutes_left(now)
    unit = "minute" if n == 1 else "minutes"
    return ("I just read something from outside, like a web page or an email, so I can't do that on my own for "
            "another %d %s. Tell me again in your own words and I'll do it." % (n, unit))


def marked(text, mark=AFTER_MARK) -> str:
    """text with the mark in front, once."""
    text = "" if text is None else str(text)
    return text if text.startswith(mark) else (mark + " " + text).strip()


def _long_words(text) -> list:
    return [w.lower() for w in _WORD_RE.findall(str(text or "")) if len(w) >= 4]


def said_himself(text, *, now=None, exact=False) -> bool:
    """True when at least two thirds of the longer words (4 letters or more) of text stand in the messages Jordan
    sent in this chat within the last 5 minutes. His messages are the ones the words route handed to
    rivia_action_gate (memory only). Late copies don't count. When the recent messages come from more than one chat,
    or carry no chat, it can't be told which chat this is: False. No longer words at all: False."""
    words = _WORD_RE.findall(text.casefold()) if exact and isinstance(text, str) else _long_words(text)
    if not words:
        return False
    try:
        import rivia_action_gate as gate
        ts = time.time() if now is None else float(now)
        recent = [m for m in list(gate.RECENT_MESSAGES) if 0 <= ts - m[0] <= gate.RECENT_WINDOW_S and not m[4]]
    except Exception:  # noqa: BLE001  can't read his messages: treat it as not said
        return False
    if not recent:
        return False
    newest_chat = max(recent, key=lambda m: m[0])[1]
    if newest_chat is None:
        return False
    recent = [m for m in recent if m[1] == newest_chat]
    if exact:
        phrase = " " + " ".join(text.casefold().split()) + " "
        return any(phrase in " " + " ".join(m[3].casefold().split()) + " " for m in recent)
    said = set()
    for m in recent:
        said.update(w.lower() for w in _WORD_RE.findall(m[3]))
    hits = sum(1 for w in words if w in said)
    return hits >= OWN_WORDS_SHARE * len(words) - 1e-9
