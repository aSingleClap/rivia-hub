# rivia_turn_app.py: the phone app's combined before-reply context (GET /phone/v1/turn/context, refactor piece 6).
#
#   GET /phone/v1/turn/context?after=<id>[&preview=1][&mem_max=8000]  (mem_max: the phone's memory limit, 4000-8000)
#       Runs the mood/style/caution/permissions half (rivia_emotion_app.line_after) and the memory recall half
#       (rivia_memory_app.context_after) at the same time in one HTTP round trip.
#       - With ?after=<id>: one Flash wait and one day-log line, answering:
#         {"ok": true, "line", "shadow", "style", "caution", "permissions", "read", "waited_ms", "memory": {...}, "actions": [...]}.
#       - Without ?after: no waits; answers line_reply()'s fields plus "memory" and "actions".
#       - If one half raises, the other still answers 200 (failed line -> empty strings and read "error";
#         failed memory -> {"ok": false, "code": "internal"}). Returns 500 only when both halves fail.
#
# Plain HTTP behind the app token, read-only (never changes Rivia's mood), never an MCP tool.
import asyncio

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

PATH = "/phone/v1/turn/context"
ALL_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]


def _err(status, code, msg):
    return JSONResponse({"ok": False, "code": code, "error": msg}, status_code=status)


async def _run_line(after):
    import rivia_emotion_app as eapp
    return await eapp.line_after(after)


async def _run_memory(after, record, mem_max=None):
    import rivia_memory_app as mapp
    return await mapp.context_after(after, record=record, limit=mapp.mem_limit(mem_max))


async def _run_actions(record):
    try:
        import rivia_connectors as connectors
        return await asyncio.to_thread(connectors.consume_decided_actions, record=record)
    except Exception:  # noqa: BLE001
        return []


async def _run_routine_notes_waiting():
    try:
        import rivia_routines as routines
        return int(await asyncio.to_thread(routines.waiting_notes_count))
    except Exception:  # noqa: BLE001
        return 0


async def context(request: Request):
    if request.method not in ("GET", "HEAD"):
        return _err(405, "method_not_allowed", "use GET")
    try:
        after = request.query_params.get("after")
        record = request.query_params.get("preview") != "1"
        line_res, mem_res = await asyncio.gather(
            _run_line(after),
            _run_memory(after, record, request.query_params.get("mem_max")),
            return_exceptions=True,
        )
        for r in (line_res, mem_res):
            if isinstance(r, BaseException) and not isinstance(r, Exception):
                raise r
        line_err = isinstance(line_res, Exception)
        mem_err = isinstance(mem_res, Exception)
        if line_err and mem_err:
            return _err(500, "internal", "%s; %s" % (type(line_res).__name__, type(mem_res).__name__))
        if line_err:
            out = {
                "ok": True,
                "line": "",
                "shadow": False,
                "style": "",
                "delivery": {"voice": "", "text": ""},
                "caution": "",
                "permissions": "",
                "read": "error",
            }
            if after is not None:
                out["waited_ms"] = 0
        else:
            out = dict(line_res)
            out["ok"] = True
        out["memory"] = {"ok": False, "code": "internal"} if mem_err else mem_res
        out["actions"] = await _run_actions(record)
        out["routine_notes_waiting"] = await _run_routine_notes_waiting()
        try:
            import rivia_approval_feed
            out["approvals_waiting"] = await asyncio.to_thread(rivia_approval_feed.waiting_count)
        except Exception:  # noqa: BLE001
            out["approvals_waiting"] = 0
        try:
            import rivia_speak
            out["talk"] = await asyncio.to_thread(rivia_speak.context, preview=not record or request.method == "HEAD")
        except Exception:
            out["talk"] = {"waiting": 0, "held": 0, "mode": "wait"}
        return JSONResponse(out)
    except Exception as e:  # noqa: BLE001
        return _err(500, "internal", type(e).__name__)


def routes():
    """What rivia_server hands build_app beside the other phone routes. Every method lands here (405 for non-GET/HEAD)
    so none falls through to the MCP mounts."""
    return [Route(PATH, context, methods=ALL_METHODS)]
