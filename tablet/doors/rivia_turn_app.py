# rivia_turn_app.py: the phone app's combined before-reply context (GET /phone/v1/turn/context, refactor piece 6).
#
#   GET /phone/v1/turn/context?after=<id>[&preview=1][&mem_max=8000]  (mem_max: the phone's memory limit, 4000-8000)
#       Runs the mood/style/caution/permissions half (rivia_emotion_app.line_after) and the memory recall half
#       (rivia_memory_app.context_after) at the same time in one HTTP round trip.
#       - With ?after=<id>: one Flash wait and one day-log line, answering:
#         {"ok": true, "line", "shadow", "style", "caution", "permissions", "read", "waited_ms", "memory": {...}, "actions": [...]}.
#       - Without ?after: no waits; answers line_reply()'s fields plus "memory" and "actions".
#       - live=1&chat=<chat id> (T265): a fast live call. "memory" holds everything she remembers instead of a selection (mem_max up to
#         16000), because in a call nothing can be looked up between his question and her answer.
#       - If one half raises, the other still answers 200 (failed line -> empty strings and read "error";
#         failed memory -> {"ok": false, "code": "internal"}). Returns 500 only when both halves fail.
#
# T156 (C): GET /phone/v1/turn/context?private=1 is a private chat. It answers the same shape with nothing in it (line,
#       style, caution, permissions "", actions [], no talk, a fixed memory sentence, delivery notes for the default
#       palette) and touches nothing: no mood-line log, no last_used, no question shown, no Confirm result consumed, no
#       wait for a Flash read, no database or file opened. Any query key beginning with "priv" counts as private.
#
# T170: GET /phone/v1/turn/context?use=name[,name] (also repeated use=) is an @ mention of one or two plugins. The reply
#       then also holds "plugins" (a list, one item per name, at most 2) and, when exactly one name was asked for, "plugin"
#       (that same item): {"ok": true, "name", "label", "text",
#       "needs": [...]}, text being the bundle's instructions and tool list for this reply only, at most 1,800 characters
#       each, or {"ok": false, "name", "reason"} when the name is unknown, the plugin is switched off or refused, or the
#       chat is private (a private chat has no plugins and reads nothing). A third name is dropped with "plugin_note".
#       Without ?use= the reply has neither key. A plugin grants nothing; it is text for her, nothing more.
#
# Plain HTTP behind the app token, read-only (never changes Rivia's mood), never an MCP tool.
import asyncio
import json
from importlib import import_module

from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.background import BackgroundTask

import rivia_perf as perf
import rivia_store as store

PATH = "/phone/v1/turn/context"
ALL_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]


PRIVATE_MEMORY_TEXT = "This is a private chat: you have no memories here and nothing is saved."
PRIVATE_ANSWER = {"ok": True, "private": True, "stored": False}

_IMAGE_PATH = "/phone/v1/turn/image"
_BODY_LIMITS = {
    "/phone/v1/turn/words": ("rivia_trust_app", "MAX_BODY"),
    "/phone/v1/turn/reply": ("rivia_appraisal_app", "REPLY_MAX_BODY"),
    "/phone/v1/turn/usage": ("rivia_progress_app", "MAX_USAGE_BODY"),
    "/phone/v1/turn/notifications_note": ("rivia_connectors_app", "TAINT_MAX_BODY"),
    "/phone/v1/turn/presence": ("rivia_connectors_app", "PRESENCE_MAX_BODY"),
    "/phone/v1/turn/sense": ("rivia_sense_app", "MAX_SENSE_BYTES"),
    "/phone/v1/settings/trust/feedback": ("rivia_trust_app", "MAX_BODY"),
    "/phone/v1/settings/appraisal": ("rivia_appraisal_app", "MAX_BODY"),
    "/phone/v1/settings/progress": ("rivia_progress_app", "MAX_BODY"),
}
_PRIVATE_SETTINGS = frozenset(path for path in _BODY_LIMITS if path.startswith("/phone/v1/settings/"))
_PRIVATE_REPLY_TURNS = {PATH, _IMAGE_PATH, "/phone/v1/turn/words", "/phone/v1/turn/reply", "/phone/v1/turn/usage"}


def protects_request(path):
    return path.startswith("/phone/v1/turn/") or path in _PRIVATE_SETTINGS


def has_private_reply(path):
    """These handlers use the precomputed request state to return their private response."""
    return path in _PRIVATE_REPLY_TURNS or path in _PRIVATE_SETTINGS


class InvalidRequestBody(Exception):
    def __init__(self, status, code, message):
        self.response = _err(status, code, message)


class _ObjectPairs(list):
    """Keep duplicate JSON keys until the top-level flags have been checked."""


def request_private(request):
    """True when the turn is private. A turn route reached without the wrapper's classification (no flag on the
    request) counts as private and stores nothing, not as an ordinary turn. Settings routes that are not turns are not
    covered."""
    flag = getattr(request.state, "is_private", None)
    if flag is None:
        return protects_request(request.url.path)   # only the routes the wrapper classifies; other settings are not turns
    return bool(flag)


async def request_is_private(request):
    """Classify one turn or message-related settings request before dispatch.

    A missing flag is an ordinary turn. The app must send the flag for a private chat.
    The presence of a priv-prefixed query key marks the request. In JSON, only the
    boolean false leaves a priv-prefixed key unmarked, even when keys are repeated.
    Invalid or oversized bodies raise before the handler or call logger can run.
    """
    from rivia_phone_paths import MAX_BODY_BYTES

    path = request.url.path
    query_marked = any(key.lower().startswith("priv") for key in request.query_params)
    image = path == _IMAGE_PATH
    try:
        if image:
            from rivia_memory import IMAGE_MAX

            data = bytearray()
            async for chunk in request.stream():
                if len(data) + len(chunk) > IMAGE_MAX:
                    raise InvalidRequestBody(413, "too_big", "a photo is at most %d bytes" % IMAGE_MAX)
                data.extend(chunk)
            if data.startswith(b"\xff\xd8\xff"):
                request.state.image_body = data
                return query_marked
            raw = data
        else:
            raw = await request.body()
            module_limit = _BODY_LIMITS.get(path)
            limit = getattr(import_module(module_limit[0]), module_limit[1]) if module_limit else MAX_BODY_BYTES
            if path == "/phone/v1/turn/talk":
                limit = 16384
            if len(raw) > limit:
                if path == "/phone/v1/turn/sense":
                    raise InvalidRequestBody(400, "bad_request", "send a valid JSON body within the size limit")
                raise InvalidRequestBody(413, "too_big", "body is over %d bytes" % limit)
    except ClientDisconnect:
        raise InvalidRequestBody(400, "bad_json", "body must be JSON") from None

    if not raw and request.method != "POST":
        return query_marked
    try:
        body = json.loads(raw, object_pairs_hook=_ObjectPairs)
    except (ValueError, RecursionError):
        if image:
            if not raw:
                raise InvalidRequestBody(400, "bad_request", "send the JPEG as the body") from None
            raise InvalidRequestBody(415, "not_jpeg", "send a JPEG") from None
        if path == "/phone/v1/turn/sense":
            raise InvalidRequestBody(400, "bad_request", "send a valid JSON body within the size limit") from None
        raise InvalidRequestBody(400, "bad_json", "body must be JSON") from None

    private = query_marked or (
        isinstance(body, _ObjectPairs) and any(key.lower().startswith("priv") and value is not False
                                               for key, value in body)
    )
    if image and not private:
        raise InvalidRequestBody(415, "not_jpeg", "send a JPEG")
    return private


def private_context(after=None):
    """What a private chat gets in place of the context: the normal shape, empty, and no reads or writes at all."""
    from rivia_delivery import delivery
    out = {"ok": True, "private": True, "line": "", "shadow": False, "style": "", "delivery": delivery(None, None, False),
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


_DIRECTIONS = {
    "overwhelmed": "Keep it calm. Give one practical step at a time. Skip jokes.",
    "rushed": "Lead with the answer and keep it brief.",
    "frustrated": "Stay calm, acknowledge the frustration and help directly. Skip jokes.",
    "serious": "Use plain, considerate words. Skip jokes.",
    "excited": "Share the excitement warmly.",
    "reset": "Respond to this message without carrying forward earlier stress.",
}


def _finish_fast(after, out, cue, tone):
    import rivia_memory
    import rivia_style
    import rivia_toggles
    if rivia_style.line_on() and rivia_toggles.runs("l7"):
        direction = _DIRECTIONS.get(cue)
        if tone and cue not in ("overwhelmed", "serious", "frustrated"):
            direction = _DIRECTIONS["overwhelmed" if tone == "overload" else "serious"]
        if direction:
            out["style"] = direction
            out["delivery"]["text"] = "No square brackets. " + direction
            if not tone:
                out["delivery"]["voice"] = direction
    rivia_memory.log_line(after, out.get("line") or "", out.get("style") or "")


async def _run_line(after):
    import rivia_emotion_app as eapp
    if perf.fast():
        import rivia_line_wait
        reply = await asyncio.to_thread(eapp.line_reply)
        reply.update(read="done" if rivia_line_wait.is_done(after) else "skipped", waited_ms=0)
        return reply
    return await eapp.line_after(after)


async def _run_memory(after, record, mem_max=None, live=False, chat=None):
    import rivia_memory_app as mapp
    if not live:
        return await mapp.context_after(after, record=record, limit=mapp.mem_limit(mem_max))
    return await mapp.context_after(after, record=record, limit=mapp.mem_limit(mem_max, live=True), live=True, chat=chat)


async def _run_actions(record):
    try:
        import rivia_connectors as connectors
        return await asyncio.to_thread(connectors.consume_decided_actions, record=record)
    except Exception:  # noqa: BLE001
        return []


async def _run_routine_notes_waiting():
    import rivia_routines
    return await asyncio.to_thread(rivia_routines.waiting_notes_count)


async def _approvals():
    import rivia_approval_feed
    return await asyncio.to_thread(rivia_approval_feed.waiting_count)


async def _plugins(use):
    import rivia_plugins
    return await asyncio.to_thread(rivia_plugins.for_turn, use, mark=False)


async def _independent(timing, use, *, parallel=True):
    async def optional(name, fn, *args):
        try:
            return await timing.measure(name, fn(*args))
        except Exception:
            return None

    jobs = [("notes", _run_routine_notes_waiting), ("approvals", _approvals)]
    if use:
        jobs.append(("plugins", _plugins, use))
    if parallel:
        return await asyncio.gather(*(optional(*job) for job in jobs))
    return [await optional(*job) for job in jobs]


async def context(request: Request):
    if request.method not in ("GET", "HEAD"):
        return _err(405, "method_not_allowed", "use GET")
    try:
        after = request.query_params.get("after")
        use = request.query_params.getlist("use")
        import rivia_plugins
        private = request_private(request)
        if request.method == "GET" and request.query_params.get("preview") != "1":
            rivia_plugins.mark_in_use([] if private else use)
        if private:
            out = private_context(after)
            if use:
                out.update(rivia_plugins.private_for_turn(use))
            return JSONResponse(out)
        record = request.query_params.get("preview") != "1"
        if record and request.method == "HEAD":
            # A probe must not execute a pending memory command. Keep the
            # pre-existing off-switch path unchanged.
            from adaptive import bridge
            if bridge.enabled():
                record = False
        timing = perf.Turn()
        with timing.tracking():
            out, outcome = await _assemble(request, after, record, use, timing)
        background = None
        if record and after and request.method == "GET" and perf.enabled():
            report = timing.report(outcome)
            if request.query_params.get("timing") == "1":
                out["timing"] = report
            background = BackgroundTask(perf.save, store.db_path("turn-timing"), report)
        return JSONResponse(out, status_code=500 if outcome == "error" else 200, background=background)
    except Exception as e:  # noqa: BLE001
        return _err(500, "internal", type(e).__name__)


async def _assemble(request, after, record, use, timing):
    cue = None
    if (perf.enabled() and after and len(after) <= 80 and record and request.method == "GET"
            and request.query_params.get("fast") == "1" and request.query_params.get("live") != "1"):
        import rivia_line_wait
        cue = await timing.measure("message_wait", rivia_line_wait.words_cue(after))
        timing.fast = cue != "voice"
        if cue is None:
            perf.fallback("late_words")
    parallel = perf.enabled()
    jobs = [timing.measure("line", _run_line(after)),
            timing.measure("memory", _run_memory(after, record, request.query_params.get("mem_max"),
                                                  request.query_params.get("live") == "1",
                                                  request.query_params.get("chat")))]
    if parallel:
        jobs.append(_independent(timing, use))
    results = await asyncio.gather(*jobs, return_exceptions=True)
    for r in results:
        if isinstance(r, BaseException) and not isinstance(r, Exception):
            raise r
    line_res, mem_res = results[:2]
    line_err = isinstance(line_res, Exception)
    mem_err = isinstance(mem_res, Exception)
    if line_err and mem_err:
        return {"ok": False, "code": "internal", "error": "%s; %s" % (type(line_res).__name__, type(mem_res).__name__)}, "error"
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
    tone = out["memory"].pop("_adaptive_delivery", None)
    if tone:
        delivery = dict(out.get("delivery") or {})
        delivery["voice"] = "Speak calmly in plain words. Skip laughter, jokes and playful tags."
        if tone == "overload":
            delivery["voice"] += " Give one practical step. At most one soft tag in the whole reply."
        out["delivery"] = delivery
    if timing.fast and not line_err:
        try:
            await asyncio.to_thread(_finish_fast, after, out, cue, tone)
        except Exception:
            pass
    # Normalize optional metadata before consuming a decision. A failed
    # counter cannot turn the response into a 500 after an action was claimed.
    counts = results[2] if parallel else await _independent(timing, use, parallel=False)
    if not isinstance(counts, list) or len(counts) != 2 + bool(use):
        counts = [0, 0, None]
    notes, approvals = [v if type(v) is int and v >= 0 else 0 for v in counts[:2]]
    if use:
        plugins = counts[2]
        if not isinstance(plugins, dict):
            error = {"ok": False, "name": None, "reason": "Plugins couldn't be read right now."}
            plugins = {"plugin": error, "plugins": [error]}
    out["actions"] = await timing.measure("actions", _run_actions(record))
    out["routine_notes_waiting"], out["approvals_waiting"] = notes, approvals
    try:
        import rivia_speak
        out["talk"] = await timing.measure("talk", asyncio.to_thread(rivia_speak.context, preview=not record or request.method == "HEAD"))
    except Exception:
        out["talk"] = {"waiting": 0, "held": 0, "mode": "wait"}
    if use:
        out.update(plugins)
    return out, "partial" if line_err or mem_err else "ok"


def routes():
    """What rivia_server hands build_app beside the other phone routes. Every method lands here (405 for non-GET/HEAD)
    so none falls through to the MCP mounts."""
    return [Route(PATH, context, methods=ALL_METHODS)]
