"""Phone routes for deep research: its screen and Jordan's taps. App button only (never Gemini, never an admin token).

  GET  /phone/v1/screens/research
  POST /phone/v1/settings/research  {"action": "approve_card"|"decline_card"|"edit_plan"|"ask_changes"|"start"|
                                     "cancel"|"delete"|"check_again"|"limits", ...}
  approve_card, ask_changes, edit_plan and start must send back the item's "version" from the screen; an old or
  missing one answers 409 {"code": "changed", "error": "This changed. Look again."} and does nothing.

A tap only records itself; the worker (rivia_research.tick) sends, and only what a tap allowed.
"""
import asyncio
import json

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

import rivia_research as research
from rivia_phone_paths import ALL_METHODS

STATUS = {"not_allowed": 403, "not_found": 404, "bad_request": 400, "disabled": 409, "wrong_state": 409, "busy": 409,
          "limit": 409, "sending_now": 409, "not_finished": 409, "too_many_changes": 409, "changed": 409,
          "expired": 409, "plan_too_long": 409, "clock": 409, "cancel_pending": 409, "too_soon": 409}


def _error(status, code, message):
    return JSONResponse({"ok": False, "code": code, "error": message}, status_code=status)


async def screen(request: Request):
    if request.method not in ("GET", "HEAD"):
        return _error(405, "method_not_allowed", "use GET")
    try:
        return JSONResponse(await asyncio.to_thread(research.screen))
    except Exception as exc:
        return _error(500, "internal", type(exc).__name__)


async def settings(request: Request):
    if request.method != "POST":
        return _error(405, "method_not_allowed", "use POST")
    try:
        body = json.loads(await request.body())
    except ValueError:
        return _error(400, "bad_request", "send JSON")
    try:
        out = await asyncio.to_thread(research.settings, body, door="app_button")
    except Exception as exc:
        return _error(500, "internal", type(exc).__name__)
    return JSONResponse(out, status_code=200 if out.get("ok") else STATUS.get(out.get("code"), 400))


def routes():
    return [
        Route("/phone/v1/screens/research", screen, methods=ALL_METHODS),
        Route("/phone/v1/settings/research", settings, methods=ALL_METHODS),
    ]
