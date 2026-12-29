"""Anonymous tablet context timings. Never persist a request, ID, message, or exception."""
import json
import os
import sqlite3
import time
from contextlib import closing, contextmanager
from contextvars import ContextVar


_current = ContextVar("turn_perf", default=None)
STAGES = frozenset(("line", "memory", "actions", "notes", "approvals", "talk", "plugins",
                    "message_wait", "semantic", "adaptive", "total"))
OUTCOMES = frozenset(("ok", "partial", "error"))
FALLBACKS = frozenset(("cold", "timeout", "unavailable", "late_words", "busy"))


def enabled():
    return os.getenv("RIVIA_FAST_CONTEXT", "1") != "0"


class Turn:
    def __init__(self):
        self.fast = False
        self.started = time.monotonic()
        self.stages = {}
        self.fallback = ""

    @contextmanager
    def tracking(self):
        token = _current.set(self)
        try:
            yield
        finally:
            _current.reset(token)

    async def measure(self, name, job):
        started = time.monotonic()
        try:
            return await job
        finally:
            self.stages[name] = elapsed(started)

    def report(self, outcome):
        self.stages["total"] = elapsed(self.started)
        return {"ms": {k: self.stages[k] for k in STAGES if k in self.stages},
                "outcome": outcome if outcome in OUTCOMES else "error",
                "fallback": self.fallback if self.fallback in FALLBACKS else ""}


def fast():
    turn = _current.get()
    return bool(turn and turn.fast)


def semantic_timeout():
    """Leave room for selection, adaptive memory and follow-ups in an 800 ms turn."""
    turn = _current.get()
    if not turn or not turn.fast:
        return 0.35
    return max(0, min(0.35, 0.65 - (time.monotonic() - turn.started)))


def elapsed(start):
    return round((time.monotonic() - start) * 1000, 2)


def fallback(reason):
    turn = _current.get()
    if turn and not turn.fallback and reason in FALLBACKS:
        turn.fallback = reason


@contextmanager
def stage(name):
    turn = _current.get()
    started = time.monotonic()
    try:
        yield
    finally:
        if turn:
            turn.stages[name] = elapsed(started)


def save(path, report):
    """Run after the response. Keep the last 1000 turns, drop a sample on contention."""
    try:
        with closing(sqlite3.connect(path, timeout=0.05)) as db, db:
            db.execute("create table if not exists turns(id integer primary key, at integer, timing text)")
            db.execute("insert into turns(at,timing) values (?,?)", (int(time.time()), json.dumps(report)))
            db.execute("delete from turns where id <= (select max(id) - 1000 from turns)")
    except (OSError, sqlite3.Error):
        pass
