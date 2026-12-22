"""One activity view for the app-token phone door (T160).

GET /phone/v1/screens/activity   what is running, scheduled, done and waiting on Jordan, in one body

App only (door app_button). Read-only: there is no settings route. Rivia's own reading tool is my_activity in her
registry, which calls rivia_activity.tool_my_activity()."""
import asyncio

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

import rivia_activity as activity
from rivia_phone_paths import ALL_METHODS

SCREEN_PATH = "/phone/v1/screens/activity"
DOOR = "app_button"


def _error(code, message):
    return {"ok": False, "code": code, "error": message}


def handle_get(*, door=DOOR, now=None):
    if door != DOOR:
        return 403, _error("not_allowed", "app only")
    return 200, activity.view(now)


async def screen(request: Request):
    if request.method not in ("GET", "HEAD"):
        return JSONResponse(_error("method_not_allowed", "use GET"), status_code=405)
    try:
        status, reply = await asyncio.to_thread(handle_get)
    except Exception as exc:  # noqa: BLE001  same 500 shape as the other phone doors
        return JSONResponse(_error("internal", type(exc).__name__), status_code=500)
    return JSONResponse(reply, status_code=status)


def routes():
    return [Route(SCREEN_PATH, screen, methods=ALL_METHODS)]
