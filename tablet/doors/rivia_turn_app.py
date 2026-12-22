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
# T156 (C): GET /phone/v1/turn/context?private=1 is a private chat. It answers the same shape with nothing in it (line,
#       style, caution, permissions "", actions [], no talk, a fixed memory sentence, delivery notes for the default
#       palette) and touches nothing: no mood-line log, no last_used, no question shown, no Confirm result consumed, no
#       wait for a Flash read, no database or file opened. Any ?private= value except 0 or false counts as private.
#
# T170: GET /phone/v1/turn/context?use=day[,errands] (also repeated use=) is an @ mention of one or two plugins. The reply
#       then also holds "plugins" (a list, one item per name, at most 2) and, when exactly one name was asked for, "plugin"
#       (that same item): {"ok": true, "name", "label", "text",
#       "needs": [...]}, text being the bundle's instructions and tool list for this reply only, at most 1,800 characters
#       each, or {"ok": false, "name", "reason"} when the name is unknown, the plugin is switched off or refused, or the
#       chat is private (a private chat has no plugins and reads nothing). A third name is dropped with "plugin_note".
#       Without ?use= the reply has neither key. A plugin grants nothing; it is text for her, nothing more.
#
# Plain HTTP behind the app token, read-only (never changes Rivia's mood), never an MCP tool.
import asyncio

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

PATH = "/phone/v1/turn/context"
ALL_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]


PRIVATE_MEMORY_TEXT = "This is a private chat: you have no memories here and nothing is saved."
PRIVATE_ANSWER = {"ok": True, "private": True, "stored": False}


def is_private(value):
    """A "private" flag from a JSON body. Only false means a normal chat: true, anything else that isn't a boolean
    (a string, a number, null, a list) counts as private, so a garbled flag fails toward privacy."""
    return value is not False


def query_private(params):
    """The ?private= flag of a GET or an image POST. Absent means normal; "0" or "false" means normal; anything else
    (1, true, empty, odd text) means private."""
    if "private" not in params:
        return False
    return str(params.get("private")).strip().lower() not in ("0", "false")


def private_context(after=None):
    """What a private chat gets in place of the context: the normal shape, empty, and no reads or writes at all."""
    from rivia_delivery import delivery
    out = {"ok": True, "line": "", "shadow": False, "style": "", "delivery": delivery(None, None, False),
           "caution": "", "permissions": "",
           "memory": {"ok": True, "on": True, "text": PRIVATE_MEMORY_TEXT,
                      "counts": {"profile": 0, "hits": 0, "today": 0, "question": 0}},
           "actions": [], "routine_notes_waiting": 0, "approvals_waiting": 0,
           "talk": {"waiting": 0, "held": 0, "mode": "wait"}}
    if after is not None:
        out["read"] = "skipped"
        out["waited_ms"] = 0
    return out


CHANNELS = ("text", "voice")


def channel_of(body):
    """The copy's channel: "text" (the default) or "voice". Returns None for anything else."""
    ch = body.get("channel", "text")
    return ch if ch in CHANNELS else None


def tag_channel(kind, message_id, channel):
    """Voice copies are kept in the day log like typed ones, with channel "voice" in the row's meta. Text rows carry
    no channel. Never raises; returns True when a row was tagged."""
    if channel != "voice" or not isinstance(message_id, str) or not message_id:
        return False
    try:
        import json

        import rivia_memory as memory
        con = memory.today_open()
        try:
            row = con.execute("select id, meta from events where kind = ? and message_id = ?",
                              (kind, message_id)).fetchone()
            if row is None:
                return False
            meta = json.loads(row[1] or "{}")
            if meta.get("channel") == "voice":
                return False
            meta["channel"] = "voice"
            con.execute("update events set meta = ? where id = ?", (json.dumps(meta, sort_keys=True), row[0]))
            con.commit()
            return True
        finally:
            con.close()
    except Exception:  # noqa: BLE001
        return False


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
        use = request.query_params.getlist("use")
        if query_private(request.query_params):
            out = private_context(after)
            if use:
                import rivia_plugins
                out.update(rivia_plugins.private_for_turn(use))
            return JSONResponse(out)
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
        if use:
            try:
                import rivia_plugins
                out.update(await asyncio.to_thread(rivia_plugins.for_turn, use))
            except Exception:  # noqa: BLE001
                res = {"ok": False, "name": None, "reason": "Plugins couldn't be read right now."}
                out.update({"plugin": res, "plugins": [res]})
        return JSONResponse(out)
    except Exception as e:  # noqa: BLE001
        return _err(500, "internal", type(e).__name__)


def routes():
    """What rivia_server hands build_app beside the other phone routes. Every method lands here (405 for non-GET/HEAD)
    so none falls through to the MCP mounts."""
    return [Route(PATH, context, methods=ALL_METHODS)]
