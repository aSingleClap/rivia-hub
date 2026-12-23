"""The public webhook address: POST /hook/v1/<secret> (a "webhook" trigger).

This is the ONLY path that skips the bearer gate besides /health and POST /phone/v1/login, and it is decided here,
outside the gate, by one rule: the path starts with exactly "/hook/v1/". Everything under that prefix is answered
by this file and never reaches any other route; everything else goes to the gated app untouched. So no trick with
slashes, dots, encoding, case or extra segments can make another route skip sign-in: a path is either under the prefix
(then it can only ever be a hook call) or it is not (then the gate decides, as before).

What the call may do:
  - the secret is 32 random bytes, url-safe (43 characters). Only its SHA-256 is stored (rivia_triggers, table hooks),
    and the known hashes are also kept in memory: an unknown address never touches the database. The secret is
    compared in constant time against every known hash, and the limits are checked before any database work.
  - the body, headers and query are never read: this file looks only at the method and the path. The call says
    only "this happened". A body of any size is simply never read (the server discards it).
  - every wrong, old or deleted address gets the same plain 404 (the same body the gate gives an unknown path).
    Wrong or missing method on any /hook/v1/ path: 405, whatever the address. Good call: 204, no content.
  - limits: 10 calls a minute for each address, 60 a minute for all unknown ones together, then 429.
  - a trigger that is switched off, triggers switched off, or agents paused: 204 and nothing happens (rivia_triggers).
  - what a webhook starts counts as outside text (rivia_triggers.OUTSIDE_KINDS).
The access log shows the path as /hook/v1/... (see rivia_server._AccessFormatter); nothing here logs a path.
"""
import asyncio
import re
import threading
import time
from collections import deque

from starlette.responses import JSONResponse, Response

PREFIX = "/hook/v1/"
SECRET_RE = re.compile(r"[A-Za-z0-9_-]{43}")   # token_urlsafe(32), ASCII only
PER_ADDRESS_PER_MIN = 10
UNKNOWN_PER_MIN = 60
WINDOW_S = 60.0
CLOCK = time.monotonic

_LOCK = threading.Lock()
_HITS: dict = {}


def allow(bucket, limit):
    """True when this call fits under limit calls in the last minute (and counts it)."""
    now = CLOCK()
    with _LOCK:
        hits = _HITS.setdefault(bucket, deque())
        while hits and now - hits[0] >= WINDOW_S:
            hits.popleft()
        if len(hits) >= limit:
            return False
        hits.append(now)
        return True


def reset_limits():
    with _LOCK:
        _HITS.clear()


async def _not_found(scope, receive, send):
    # The same body and status the bearer gate gives any unknown path.
    await JSONResponse({"error": "not_found"}, status_code=404)(scope, receive, send)


async def _handle(scope, receive, send):
    import rivia_triggers as triggers
    if scope.get("method") != "POST":
        return await Response(status_code=405, headers={"Allow": "POST"})(scope, receive, send)
    candidate = scope["path"][len(PREFIX):]
    found = triggers.hook_lookup(candidate) if SECRET_RE.fullmatch(candidate) else None   # memory only, no database
    if found is None:
        if not allow("unknown", UNKNOWN_PER_MIN):
            return await JSONResponse({"error": "too_many"}, status_code=429)(scope, receive, send)
        return await _not_found(scope, receive, send)
    tid, digest = found
    if not allow(("hook", digest), PER_ADDRESS_PER_MIN):   # per address, so a new address starts fresh
        return await JSONResponse({"error": "too_many"}, status_code=429)(scope, receive, send)
    await asyncio.to_thread(triggers.on_hook, tid, digest)   # never raises; does nothing when anything is off
    return await Response(status_code=204)(scope, receive, send)


class HookGate:
    """Outermost ASGI wrapper: /hook/v1/... is answered here, everything else goes to the app untouched."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope.get("path", "").startswith(PREFIX):
            return await _handle(scope, receive, send)
        if scope["type"] == "websocket" and scope.get("path", "").startswith(PREFIX):
            return await send({"type": "websocket.close", "code": 1008})   # never a handshake on the hook path
        return await self.app(scope, receive, send)


def wrap(app):
    return HookGate(app)
