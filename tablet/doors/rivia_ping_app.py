# rivia_ping_app.py: the phone app's lightweight status ping (GET /phone/v1/ping, refactor piece 5).
#
#   GET /phone/v1/ping   behind the app token (401 without it, 403 for the admin token, 405 for non-GET):
#                        {"ok": true, "server": <short sha or "unknown">, "started_at": <epoch ms>,
#                         "switches": {<switch id>: true|false}, "routes": [<mounted /phone/v1/ paths>],
#                         "late_copy_min": <current Layer 3 value, default 30>,
#                         "tools_version": <short hash of listed Rivia tools>,
#                         "tool_budgets": {<tool name>: <budget seconds>}}
#
# Fast and cheap: no database writes, no network, no Flash. INSTALLED_COMMIT is read once at server start from
# the code folder the server runs from; "routes" is built from the routes actually mounted on the app.
#
# Same pattern as the other phone routes: plain HTTP behind the app token, never an MCP tool, never in
# /rivia/v1/mcp or /hub/v1/mcp tools/list.
import asyncio
import os
import time

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

import rivia_paths

PATH = "/phone/v1/ping"
ALL_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
# The deploy writes INSTALLED_COMMIT at the code folder's top (beside rivia_server.py), not in doors/.
COMMIT_PATH = os.path.join(rivia_paths.CODE_ROOT, "INSTALLED_COMMIT")
STARTED_AT = int(time.time() * 1000)
_HEX = set("0123456789abcdefABCDEF")


def _err(status, code, msg):
    return JSONResponse({"ok": False, "code": code, "error": msg}, status_code=status)


def read_commit(path=None):
    """First 7 hex chars of INSTALLED_COMMIT's first line, or 'unknown' if missing, unreadable or non-hex."""
    p = COMMIT_PATH if path is None else path
    try:
        with open(p, encoding="utf-8") as f:
            line = f.readline().strip()
    except (OSError, UnicodeError):
        return "unknown"
    s = line[:7]
    if len(s) == 7 and all(c in _HEX for c in s):
        return s.lower()
    return "unknown"


def switches_map():
    """{switch id: True when its state runs (rivia_toggles.RUNS), else False}, from rivia_toggles.states()."""
    import rivia_connector_compat as compat
    import rivia_toggles as toggles
    sts = toggles.states()
    return compat.switches_map_for_phone({sid: (sts[sid][0] in toggles.RUNS) for sid in toggles.SWITCHES if sid in sts})


def mounted_phone_routes(app):
    """Sorted, unique /phone/v1/ paths actually mounted on the server app."""
    paths = set()
    for r in getattr(app, "routes", ()) or ():
        p = getattr(r, "path", None)
        if isinstance(p, str) and p.startswith("/phone/v1/"):
            paths.add(p)
    return sorted(paths)


def late_copy_min():
    """Current Layer 3 late_copy_min value (default 30). Reads overrides JSON only; never touches a DB."""
    try:
        import rivia_appraisal_settings as asettings
        return int(asettings.effective()["values"]["events.late_copy_min"])
    except Exception:  # noqa: BLE001
        return 30


def tools_info():
    """(tools_version, tool_budgets) from rivia_registry (read-only, no DB writes)."""
    import rivia_registry as registry
    return registry.tools_version(), registry.tool_budgets()


async def _ping_reply(request: Request, server_sha: str, started: int):
    if request.method not in ("GET", "HEAD"):
        return _err(405, "method_not_allowed", "use GET")
    try:
        tools_ver, budgets = tools_info()
        try:
            import rivia_approval_feed
            approvals_waiting = await asyncio.to_thread(rivia_approval_feed.waiting_count)
        except Exception:  # noqa: BLE001
            approvals_waiting = 0
        return JSONResponse({
            "ok": True,
            "server": server_sha,
            "started_at": started,
            "switches": switches_map(),
            "routes": mounted_phone_routes(request.app),
            "late_copy_min": late_copy_min(),
            "tools_version": tools_ver,
            "tool_budgets": budgets,
            "approvals_waiting": approvals_waiting,
        })
    except Exception as e:  # noqa: BLE001
        return _err(500, "internal", type(e).__name__)


async def ping(request: Request):
    return await _ping_reply(request, read_commit(), STARTED_AT)


def routes(commit_path=None, started_at=None):
    """What rivia_server hands build_app beside the other phone routes. INSTALLED_COMMIT is read once here at start."""
    server_sha = read_commit(commit_path)
    started = STARTED_AT if started_at is None else int(started_at)

    async def endpoint(request: Request):
        return await _ping_reply(request, server_sha, started)

    return [Route(PATH, endpoint, methods=ALL_METHODS)]
