"""Email for the app-token phone door (T161).

GET  /phone/v1/screens/email    both switches, the label, when she last looked, the last problem, mails to her today
POST /phone/v1/settings/email   {action: watch|write_to_her|label, value}

App only (door app_button). Rivia's door never reaches these routes: they are not in her tool registry, and she has
no tool that changes these settings. Nothing here shows an email's text, subject or address."""
import asyncio

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

import rivia_mail_watch as mail_watch
from rivia_phone_paths import ALL_METHODS

SCREEN_PATH = "/phone/v1/screens/email"
SETTINGS_PATH = "/phone/v1/settings/email"
DOOR = "app_button"
ACTIONS = ("watch", "write_to_her", "label")


def _error(code, message):
    return {"ok": False, "code": code, "error": message}


def handle_get(*, door=DOOR, now=None):
    if door != DOOR:
        return 403, _error("not_allowed", "app only")
    return 200, mail_watch.screen(now)


def handle_post(body, *, door=DOOR, now=None):
    if door != DOOR:
        return 403, _error("not_allowed", "app only")
    if not isinstance(body, dict) or body.get("action") not in ACTIONS or "value" not in body:
        return 400, _error("bad_request", "send an action (%s) and a value" % ", ".join(ACTIONS))
    if body.keys() - {"action", "value"}:
        return 400, _error("bad_request", "send only action and value")
    action, value = body["action"], body["value"]
    try:
        if action == "label":
            mail_watch.set_settings(label=value, door=door, now=now)
        else:
            mail_watch.set_settings(**{action: value}, door=door, now=now)
    except mail_watch.MailWatchError as exc:
        return (403 if exc.code == "not_allowed" else 400), _error(exc.code, str(exc))
    return 200, mail_watch.screen(now)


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
