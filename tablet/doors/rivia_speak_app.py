"""Speaking-up settings for the app-token phone door."""
import asyncio

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

import rivia_speak as speak
from rivia_phone_paths import ALL_METHODS

SCREEN_PATH = "/phone/v1/screens/speak"
SETTINGS_PATH = "/phone/v1/settings/speak"
DOOR = "app_button"


def _error(code, message):
    return {"ok": False, "code": code, "error": message}


def handle_get(*, door=DOOR):
    if door != DOOR:
        return 403, _error("not_allowed", "app only")
    return 200, {"ok": True, **speak.get_settings()}


def handle_post(body, *, door=DOOR):
    if door != DOOR:
        return 403, _error("not_allowed", "app only")
    try:
        saved = speak.update_settings(body)
    except ValueError as exc:
        return 400, _error("bad_request", str(exc))
    return 200, {"ok": True, **saved}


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
