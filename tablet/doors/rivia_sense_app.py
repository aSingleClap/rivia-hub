"""Sensing routes behind the phone's app-token bearer gate."""
import asyncio
import json

from starlette.requests import ClientDisconnect
from starlette.responses import JSONResponse
from starlette.routing import Route

import rivia_context as context
from rivia_phone_paths import ALL_METHODS

SENSE_PATH = "/phone/v1/turn/sense"
SCREEN_PATH = "/phone/v1/screens/places"
PLACES_PATH = "/phone/v1/settings/places"
WIFI_PATH = "/phone/v1/settings/wifi"
MAX_SENSE_BYTES = 8 * 1024
DOOR = "app_button"


def _error(status, code, message):
    return JSONResponse({"ok": False, "code": code, "error": message}, status_code=status)


async def _body(request, limit):
    if limit is None:
        return await request.json()
    content = bytearray()
    async for chunk in request.stream():
        if len(content) + len(chunk) > limit:
            raise ValueError("body is over 8192 bytes")
        content.extend(chunk)
    return json.loads(content)


async def _post(request, operation, *, limit=None, return_screen=False):
    if request.method != "POST":
        return _error(405, "method_not_allowed", "use POST")
    try:
        body = await _body(request, limit)
    except (ValueError, RecursionError, ClientDisconnect):
        return _error(400, "bad_request", "send a valid JSON body within the size limit")
    try:
        result = await asyncio.to_thread(operation, body, door=DOOR)
        if return_screen:
            result = await asyncio.to_thread(context.places_screen, door=DOOR)
        return JSONResponse(result)
    except ValueError as exc:
        return _error(400, "bad_request", str(exc))
    except Exception:
        return _error(500, "internal", "sensing is unavailable")


async def sense(request):
    return await _post(request, context.record_sense, limit=MAX_SENSE_BYTES)


async def screen(request):
    if request.method not in ("GET", "HEAD"):
        return _error(405, "method_not_allowed", "use GET")
    try:
        return JSONResponse(await asyncio.to_thread(context.places_screen, door=DOOR))
    except Exception:
        return _error(500, "internal", "sensing is unavailable")


async def places(request):
    return await _post(request, context.update_places, return_screen=True)


async def wifi(request):
    return await _post(request, context.update_wifi, return_screen=True)


def routes():
    return [
        Route(SENSE_PATH, sense, methods=ALL_METHODS),
        Route(SCREEN_PATH, screen, methods=ALL_METHODS),
        Route(PLACES_PATH, places, methods=ALL_METHODS),
        Route(WIFI_PATH, wifi, methods=ALL_METHODS),
    ]
