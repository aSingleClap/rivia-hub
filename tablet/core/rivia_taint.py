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
