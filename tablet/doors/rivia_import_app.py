"""Bring saved memories over from ChatGPT, Gemini and Claude (T166). App only.

GET  /phone/v1/screens/import     the imports and their items (pending, accepted, rejected)
POST /phone/v1/settings/import    {action: start | accept | edit | reject | accept_all | reject_all | undo_import, ...}

  start        {source: chatgpt|gemini|claude|other, import_id, part?, parts?, text}
  accept       {id}                 reject {id}
  edit         {id, text, kind?, about?}      edit, then accept
  accept_all   {import_id}          reject_all {import_id}       undo_import {import_id}

App only (door app_button). Rivia's door never reaches these routes: they are not in her tool registry, and nothing a
model says can accept an item. The pasted text is data (see memory/rivia_import.py)."""
import asyncio

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

import rivia_import as imp
from rivia_phone_paths import ALL_METHODS

SCREEN_PATH = "/phone/v1/screens/import"
SETTINGS_PATH = "/phone/v1/settings/import"
DOOR = "app_button"
ACTIONS = ("start", "accept", "edit", "reject", "accept_all", "reject_all", "undo_import")


def _error(code, message):
    return {"ok": False, "code": code, "error": message}


def handle_get(*, door=DOOR, now=None):
    if door != DOOR:
        return 403, _error("not_allowed", "app only")
    return 200, imp.screen(now)


def handle_post(body, *, door=DOOR, now=None):
    if door != DOOR:
        return 403, _error("not_allowed", "app only")
    if not isinstance(body, dict) or body.get("action") not in ACTIONS:
        return 400, _error("bad_request", "send an action: " + ", ".join(ACTIONS))
    try:
        if body["action"] == "start":
            return 200, imp.start(body, now)
        return 200, imp.decide(body, now)
    except imp.ImportError_ as exc:
        return exc.status, _error(exc.code, str(exc))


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
