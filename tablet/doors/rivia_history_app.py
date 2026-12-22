"""History auto-delete, and deleting a day or a chat (wave 3, T162): the app door.

GET  /phone/v1/screens/history   the length (off, 3, 18, 36 months), the last night's report, the Drive-backup note
POST /phone/v1/settings/history  {action: set_months | preview | delete, ...}
    {"action": "set_months", "months": 0|3|18|36}
    {"action": "preview", "day": "YYYY-MM-DD" | "chat_id": "...", "also_forget": false}   -> counts and a token
    {"action": "delete", "token": "..."}                                                  -> deletes what that preview showed

App only (door app_button). Plain HTTP routes, never MCP tools: Rivia has no tool for any of this. Replies carry numbers
and ids, never his text.
"""
import asyncio

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

import rivia_history as history
from rivia_phone_paths import ALL_METHODS

SCREEN_PATH = "/phone/v1/screens/history"
SETTINGS_PATH = "/phone/v1/settings/history"
DOOR = "app_button"
ACTIONS = ("set_months", "preview", "delete")


def _error(code, message):
    return {"ok": False, "code": code, "error": message}


def handle_get(*, door=DOOR, now=None):
    if door != DOOR:
        return 403, _error("not_allowed", "app only")
    return 200, {"ok": True, **history.get_settings(now)}


def handle_post(body, *, door=DOOR, now=None):
    if door != DOOR:
        return 403, _error("not_allowed", "app only")
    if not isinstance(body, dict) or body.get("action") not in ACTIONS:
        return 400, _error("bad_request", "send an action: " + ", ".join(ACTIONS))
    action = body["action"]
    allowed = {"set_months": {"action", "months"}, "preview": {"action", "day", "chat_id", "also_forget"},
               "delete": {"action", "token"}}[action]
    extra = body.keys() - allowed
    if extra:
        return 400, _error("bad_request", "unknown field for %s: %s" % (action, ", ".join(sorted(extra))))
    try:
        if action == "set_months":
            if "months" not in body:
                return 400, _error("bad_request", "send months")
            return 200, {"ok": True, **history.set_months(body["months"])}
        if action == "preview":
            return 200, history.preview(day=body.get("day"), chat_id=body.get("chat_id"),
                                        also_forget=body.get("also_forget", False), now=now)
        if "token" not in body:
            return 400, _error("bad_request", "send the token from the preview")
        return history.delete(body["token"], now=now)
    except history.HistoryError as exc:
        return 400, _error(exc.code, str(exc))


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
