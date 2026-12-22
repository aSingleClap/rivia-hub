"""Health data phone routes behind the app-token bearer gate (Wishlist 41).

  GET  /phone/v1/screens/health   switch state, last day received, last 14 days, what she was told today
  POST /phone/v1/settings/health  {"days": [...]} (up to 31 days) or {"action": "delete"}

Plain HTTP only, app_button door only, never MCP tools, never logs health numbers.
"""
import asyncio
import json

from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse
from starlette.routing import Route

import rivia_health_data as health_data
from rivia_phone_paths import ALL_METHODS

SCREEN_PATH = "/phone/v1/screens/health"
SETTINGS_PATH = "/phone/v1/settings/health"
DOOR = "app_button"
MAX_BODY_BYTES = 64 * 1024


def _error(code: str, message: str) -> dict:
    return {"ok": False, "code": code, "error": message}


def _reject_nonfinite(_token: str):
    raise ValueError("non-finite JSON number")


async def _read_json(request: Request, limit: int = MAX_BODY_BYTES):
    content = bytearray()
    async for chunk in request.stream():
        if len(content) + len(chunk) > limit:
            return None, (413, _error("too_large", "body is over %d bytes" % limit))
        content.extend(chunk)
    try:
        body = json.loads(content or b"null", parse_constant=_reject_nonfinite)
    except (ValueError, RecursionError):
        return None, (400, _error("bad_json", "body must be valid JSON"))
    return body, None


def handle_get(*, door=DOOR, now=None) -> tuple[int, dict]:
    if door != DOOR:
        return 403, _error("not_allowed", "app only")
    try:
        return 200, health_data.screen(door=door, now=now)
    except PermissionError:
        return 403, _error("not_allowed", "app only")


def handle_post(body, *, door=DOOR, now=None) -> tuple[int, dict]:
    if door != DOOR:
        return 403, _error("not_allowed", "app only")
    if not isinstance(body, dict):
        return 400, _error("bad_request", "send a JSON object")
    keys = set(body.keys())
    try:
        if body.get("action") == "delete":
            if keys != {"action"}:
                return 400, _error("bad_request", "delete takes no extra fields")
            res = health_data.delete_all(door=door)
            scr = health_data.screen(door=door, now=now)
            return 200, {**scr, "deleted": res["deleted"]}
        if "action" in body:
            if body.get("action") != "sync" or keys != {"action", "days"}:
                return 400, _error("bad_request", "send {days:[...]} or {action:'delete'}")
        elif keys != {"days"}:
            return 400, _error("bad_request", "send {days:[...]} or {action:'delete'}")
        return 200, health_data.ingest_days(body["days"], door=door, now=now)
    except PermissionError:
        return 403, _error("not_allowed", "app only")
    except health_data.HealthValidationError as exc:
        return 400, _error("bad_request", str(exc))
    except (ValueError, OverflowError):
        return 400, _error("bad_request", "invalid health data")


async def screen(request: Request):
    if request.method not in ("GET", "HEAD"):
        return JSONResponse(_error("method_not_allowed", "use GET"), status_code=405)
    try:
        status, reply = await asyncio.to_thread(handle_get)
    except Exception:  # noqa: BLE001
        return JSONResponse(_error("internal", "health data is unavailable"), status_code=500)
    return JSONResponse(reply, status_code=status)


async def settings(request: Request):
    if request.method != "POST":
        return JSONResponse(_error("method_not_allowed", "use POST"), status_code=405)
    try:
        body, err = await _read_json(request)
    except ClientDisconnect:
        return JSONResponse(_error("bad_request", "client disconnected"), status_code=400)
    if err is not None:
        return JSONResponse(err[1], status_code=err[0])
    try:
        status, reply = await asyncio.to_thread(handle_post, body)
    except Exception:  # noqa: BLE001
        return JSONResponse(_error("internal", "health data is unavailable"), status_code=500)
    return JSONResponse(reply, status_code=status)


def routes():
    """Every HTTP method lands here (405 for disallowed methods) so none falls through to MCP mounts."""
    return [
        Route(SCREEN_PATH, screen, methods=ALL_METHODS),
        Route(SETTINGS_PATH, settings, methods=ALL_METHODS),
    ]
