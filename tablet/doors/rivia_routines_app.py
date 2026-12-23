"""The routines screen and trigger pairing (wave 3, T179): the app door.

GET  /phone/v1/screens/routines   every routine (on or off, next run, last run) and, for one that waits for a trigger,
                                  its `trigger` field {name, state: not_chosen|waiting|ready, say}
POST /phone/v1/settings/routines  {"action": "allow_trigger" | "disallow_trigger", "routine": "<name>"}

App only (door app_button). Plain HTTP routes, never MCP tools: Rivia has no tool that pairs a routine with a trigger.
Replies carry names and states, never note text.
"""
import asyncio

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

import rivia_routines as routines
from rivia_phone_paths import ALL_METHODS

SCREEN_PATH = "/phone/v1/screens/routines"
SETTINGS_PATH = "/phone/v1/settings/routines"
DOOR = "app_button"
ACTIONS = ("allow_trigger", "disallow_trigger")
_STATUS_FOR = {"not_found": 404, "no_trigger": 409, "outside_text": 409, "not_allowed": 403}


def _error(code, message):
    return {"ok": False, "code": code, "error": message}


def handle_get(*, door=DOOR, now=None):
    if door != DOOR:
        return 403, _error("not_allowed", "app only")
    return 200, {"ok": True, "routines": routines.hub_status(now=now)}


def handle_post(body, *, door=DOOR, now=None):
    if door != DOOR:
        return 403, _error("not_allowed", "app only")
    if not isinstance(body, dict) or body.get("action") not in ACTIONS:
        return 400, _error("bad_request", "send an action: " + ", ".join(ACTIONS))
    if body.keys() - {"action", "routine"}:
        return 400, _error("bad_request", "send only action and routine")
    if not isinstance(body.get("routine"), str) or not body["routine"]:
        return 400, _error("bad_request", "send the routine name")
    fn = routines.allow_trigger if body["action"] == "allow_trigger" else routines.disallow_trigger
    try:
        trigger = fn(body["routine"], door=door, now=now)
    except routines.RoutineTriggerError as exc:
        return _STATUS_FOR.get(exc.code, 400), _error(exc.code, str(exc))
    return 200, {"ok": True, "routine": body["routine"], "trigger": trigger}


async def screen(request: Request):
    if request.method not in ("GET", "HEAD"):
        return JSONResponse(_error("method_not_allowed", "use GET"), status_code=405)
    try:
        status, reply = await asyncio.to_thread(handle_get)
    except Exception as exc:  # noqa: BLE001  same 500 shape as the other phone doors
        return JSONResponse(_error("internal", type(exc).__name__), status_code=500)
    return JSONResponse(reply, status_code=status)


async def settings(request: Request):
    if request.method != "POST":
        return JSONResponse(_error("method_not_allowed", "use POST"), status_code=405)
    try:
        body = await request.json()
    except ValueError:
        return JSONResponse(_error("bad_json", "body must be JSON"), status_code=400)
    try:
        status, reply = await asyncio.to_thread(handle_post, body)
    except Exception as exc:  # noqa: BLE001  same 500 shape as the other phone doors
        return JSONResponse(_error("internal", type(exc).__name__), status_code=500)
    return JSONResponse(reply, status_code=status)


def routes():
    return [
        Route(SCREEN_PATH, screen, methods=ALL_METHODS),
        Route(SETTINGS_PATH, settings, methods=ALL_METHODS),
    ]
