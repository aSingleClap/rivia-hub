"""Process-wide acting-tool pause after Rivia reads an agent answer."""

from contextlib import closing
import json
import sqlite3
import threading
import time

import rivia_routines as routines

NOW = time.time
INITIAL_STEP_S = 600
MAX_REMAINING_S = 1200
SAY = "I'm pausing my own actions for a few minutes after reading an agent's answer."

_LOCK = threading.Lock()
_KEY = "agent_pause"


def _load(con):
    row = con.execute("select value from meta where key = ?", (_KEY,)).fetchone() if con else None
    return json.loads(row[0]) if row else {"next_step_s": INITIAL_STEP_S, "ends_at": None}


def note_agent_answer(now=None):
    """Extend the window and persist the next step across gaps and restarts."""
    with _LOCK, closing(routines._open_rw()) as con:
        con.execute("begin immediate")
        ts = NOW() if now is None else now
        previous = _load(con)
        step = previous["next_step_s"]
        end = previous["ends_at"]
        base = ts if end is None else max(ts, end)
        updated = {"next_step_s": step / 2, "ends_at": min(base + step, ts + MAX_REMAINING_S)}
        con.execute("insert or replace into meta(key, value) values (?, ?)", (_KEY, json.dumps(updated)))
        con.commit()


def state():
    """Return the window end and next extension in seconds for the Hub."""
    with _LOCK:
        try:
            con = routines._open_ro()
            if con is not None:
                with closing(con):
                    return _load(con)
        except sqlite3.OperationalError:
            return _load(None)
        return _load(None)


def remaining(now=None):
    end = state()["ends_at"]
    ts = NOW() if now is None else now
    return 0.0 if end is None else max(0.0, min(end - ts, MAX_REMAINING_S))


def is_paused(now=None):
    return remaining(now) > 0
