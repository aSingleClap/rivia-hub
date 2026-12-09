# rivia_phone_paths.py: regrouping of /phone/v1/ routes into turn/, screens/, and settings/
# (refactor piece 7, PR A).
#
# One table (ROUTE_MAP) maps each old (path, method) to its new path. Every *_app.py keeps its
# handlers; with_new_paths() registers the new paths pointing at the same handlers (one handler
# per job, no copies of logic), enforcing each new path's allowed methods (405 for anything else).
#
# Until PR B:
#   - Old paths stay registered as aliases, and every call on one writes one line to
#     <RIVIA_DIR>/logs/old-paths.log (with 5 MB rotation, same pattern as piece 4's old-doors.log).
#   - emotion/line and memory/context have no new path (turn/context replaces both) and are logged
#     in old-paths.log until PR B deletes them.
#   - login, ping and turn/context stay at their paths and are not logged in old-paths.log.
#
# Door-wide guards (kept in PR B):
#   - PhoneBodyLimitMiddleware rejects any request body over 64 KB on /phone/v1/ with
#     413 {"ok": false, "code": "too_large", "error": ...} before the handler runs, except the
#     photo upload route (/phone/v1/turn/image and old /phone/v1/memory/image), which keeps its
#     own 4 MB photo limit.
#   - Plain HTTP only, never MCP tools, imports no tool module or fastmcp.
import os
import threading
import time

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

PREFIX = "/phone/v1/"
ALL_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
MAX_BODY_BYTES = 64 * 1024  # 65536 bytes (64 KB)
OLD_PATHS_LOG_MAX = 5 * 1024 * 1024  # 5 MB rotation, same as piece 4 PR A's old-doors.log

# One table mapping (old_path, method) -> new_path.
ROUTE_MAP = {
    # turn/: routes that run around each reply and must never hold up a reply
    # (turn/context already lives at /phone/v1/turn/context since piece 6)
    ("/phone/v1/trust/words", "POST"): "/phone/v1/turn/words",
    ("/phone/v1/appraisal/reply", "POST"): "/phone/v1/turn/reply",
    ("/phone/v1/memory/image", "POST"): "/phone/v1/turn/image",
    ("/phone/v1/progress/usage", "POST"): "/phone/v1/turn/usage",
    # screens/: GET only (cards and lists)
    ("/phone/v1/emotion", "GET"): "/phone/v1/screens/emotion",
    ("/phone/v1/progress", "GET"): "/phone/v1/screens/progress",
    ("/phone/v1/progress/usage", "GET"): "/phone/v1/screens/progress/usage",
    ("/phone/v1/trust", "GET"): "/phone/v1/screens/trust",
    ("/phone/v1/style", "GET"): "/phone/v1/screens/style",
    ("/phone/v1/appraisal", "GET"): "/phone/v1/screens/appraisal",
    ("/phone/v1/toggles", "GET"): "/phone/v1/screens/toggles",
    ("/phone/v1/memory", "GET"): "/phone/v1/screens/memory",
    ("/phone/v1/memory/items", "GET"): "/phone/v1/screens/memory/items",
    ("/phone/v1/reading", "GET"): "/phone/v1/screens/reading",
    # settings/: POST only (Jordan's edits; no existing phone route accepts PUT/PATCH/DELETE)
    ("/phone/v1/emotion", "POST"): "/phone/v1/settings/emotion",
    ("/phone/v1/progress", "POST"): "/phone/v1/settings/progress",
    ("/phone/v1/trust", "POST"): "/phone/v1/settings/trust",
    ("/phone/v1/trust/feedback", "POST"): "/phone/v1/settings/trust/feedback",
    ("/phone/v1/trust/skill", "POST"): "/phone/v1/settings/trust/skill",
    ("/phone/v1/trust/kill", "POST"): "/phone/v1/settings/trust/kill",
    ("/phone/v1/style", "POST"): "/phone/v1/settings/style",
    ("/phone/v1/appraisal", "POST"): "/phone/v1/settings/appraisal",
    ("/phone/v1/toggles", "POST"): "/phone/v1/settings/toggles",
    ("/phone/v1/memory/item", "POST"): "/phone/v1/settings/memory/item",
    ("/phone/v1/memory/question", "POST"): "/phone/v1/settings/memory/question",
    ("/phone/v1/reading", "POST"): "/phone/v1/settings/reading",
    ("/phone/v1/reading/pattern", "POST"): "/phone/v1/settings/reading/pattern",
}

# Routes that stay at their current paths (not old aliases).
STAY_PATHS = frozenset({
    "/phone/v1/login",
    "/phone/v1/ping",
    "/phone/v1/turn/context",
})

# Old paths with no new path (replaced by /phone/v1/turn/context; deleted in PR B).
RETIRED_OLD_PATHS = frozenset({
    "/phone/v1/emotion/line",
    "/phone/v1/memory/context",
})

# Every old path that writes a line to old-paths.log until PR B deletes them.
OLD_PATHS = frozenset({old for old, _ in ROUTE_MAP} | RETIRED_OLD_PATHS)
NEW_PATHS = frozenset(ROUTE_MAP.values())

# Photo upload keeps its own 4 MB limit instead of the 64 KB door limit.
IMAGE_PATHS = frozenset({
    "/phone/v1/memory/image",
    "/phone/v1/turn/image",
})

_log_lock = threading.Lock()


def is_phone_path(path: str) -> bool:
    return isinstance(path, str) and path.startswith(PREFIX)


def is_old_path(path: str) -> bool:
    """True for an old /phone/v1/ path kept as an alias until PR B."""
    return path in OLD_PATHS


def old_paths_log_path() -> str:
    """Where calls on old /phone/v1/ paths are logged: <RIVIA_DIR>/logs/old-paths.log."""
    base = os.environ.get("RIVIA_DIR") or os.path.expanduser("~/rivia")
    return os.path.join(base, "logs", "old-paths.log")


def log_old_path(method, path, status):
    """One line for one call that arrived on an old /phone/v1/ path:
        2026-12-09T18:45:00-05:00 old-path POST /phone/v1/trust/words 200
    ISO time in the tablet's zone, the word old-path, the method, the path (no query string,
    headers or token), and the HTTP status. Rotates at 5 MB (.1). Never raises, never changes
    the reply."""
    try:
        path_ = old_paths_log_path()
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        stamp = stamp[:-2] + ":" + stamp[-2:]
        clean_method = (method or "-")[:10]
        clean_path = "".join(c for c in (path or "") if c.isprintable())[:200]
        line = "%s old-path %s %s %s\n" % (
            stamp, clean_method, clean_path, status if status is not None else "-",
        )
        with _log_lock:
            os.makedirs(os.path.dirname(path_), exist_ok=True)
            try:
                if os.path.getsize(path_) > OLD_PATHS_LOG_MAX:
                    os.replace(path_, path_ + ".1")
            except OSError:
                pass
            with open(path_, "a", encoding="utf-8") as f:
                f.write(line)
    except Exception:  # noqa: BLE001
        pass


def methods_for_new_paths():
    """Return {new_path: (old_path, sorted_methods_tuple)} derived from ROUTE_MAP."""
    grouped = {}
    for (old_path, method), new_path in ROUTE_MAP.items():
        if new_path in grouped:
            prev_old, prev_methods = grouped[new_path]
            if prev_old != old_path:
                raise ValueError("ROUTE_MAP conflict for %s: %s vs %s" % (new_path, prev_old, old_path))
            prev_methods.add(method)
        else:
            grouped[new_path] = (old_path, {method})
    return {new_path: (old_path, tuple(sorted(methods))) for new_path, (old_path, methods) in grouped.items()}


def _method_guard(inner, allowed_methods):
    """Wrap an existing route handler so the new path serves only its group's methods (405 otherwise)."""
    allowed = set(allowed_methods)
    if "GET" in allowed:
        allowed.add("HEAD")
    label = " or ".join(allowed_methods)

    async def endpoint(request: Request):
        if request.method not in allowed:
            return JSONResponse(
                {"ok": False, "code": "method_not_allowed", "error": "use %s" % label},
                status_code=405,
            )
        return await inner(request)

    return endpoint


def with_new_paths(routes):
    """Keep every existing route in routes, and append one Starlette Route per new path in
    ROUTE_MAP pointing at the same handler (wrapped only with _method_guard)."""
    by_path = {getattr(r, "path", None): r for r in routes}
    new_routes = []
    for new_path, (old_path, allowed_methods) in methods_for_new_paths().items():
        old_route = by_path.get(old_path)
        if old_route is None:
            continue
        new_routes.append(
            Route(new_path, _method_guard(old_route.endpoint, allowed_methods), methods=ALL_METHODS)
        )
    return list(routes) + new_routes


async def _too_large(scope, receive, send):
    await JSONResponse(
        {"ok": False, "code": "too_large", "error": "body is over %d bytes" % MAX_BODY_BYTES},
        status_code=413,
    )(scope, receive, send)


class PhoneBodyLimitMiddleware:
    """Enforce the 64 KB request body limit on every /phone/v1/ route before its handler runs.
    Photo uploads (/phone/v1/turn/image and old /phone/v1/memory/image) keep their own limit."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path = scope.get("path", "")
        if not is_phone_path(path) or path in IMAGE_PATHS:
            return await self.app(scope, receive, send)

        for k, v in scope.get("headers") or ():
            if k.lower() == b"content-length":
                try:
                    if int(v.decode("ascii").strip()) > MAX_BODY_BYTES:
                        return await _too_large(scope, receive, send)
                except (ValueError, UnicodeDecodeError):
                    pass
                break

        chunks = []
        total = 0
        disconnected = False
        while True:
            msg = await receive()
            mtype = msg.get("type")
            if mtype == "http.disconnect":
                disconnected = True
                break
            if mtype != "http.request":
                continue
            chunk = msg.get("body", b"")
            if chunk:
                total += len(chunk)
                if total > MAX_BODY_BYTES:
                    return await _too_large(scope, receive, send)
                chunks.append(chunk)
            if not msg.get("more_body", False):
                break

        full = b"".join(chunks)
        replayed = False

        async def replay_receive():
            nonlocal replayed
            if not replayed:
                replayed = True
                if disconnected and not full:
                    return {"type": "http.disconnect"}
                return {"type": "http.request", "body": full, "more_body": False}
            if disconnected:
                return {"type": "http.disconnect"}
            return await receive()

        return await self.app(scope, replay_receive, send)


class OldPathLogMiddleware:
    """Log one line to <RIVIA_DIR>/logs/old-paths.log for every HTTP call on an old /phone/v1/
    path (PR B deletes this). Written before sending the response; never raises or alters replies."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not is_old_path(scope.get("path", "")):
            return await self.app(scope, receive, send)
        seen = {}
        method = scope.get("method", "")
        path = scope.get("path", "")

        async def spy(message):
            if message["type"] == "http.response.start" and not seen:
                seen["status"] = message.get("status")
                log_old_path(method, path, seen["status"])
            await send(message)

        try:
            await self.app(scope, receive, spy)
        finally:
            if not seen:
                log_old_path(method, path, None)
