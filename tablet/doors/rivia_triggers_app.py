"""Triggers for the app-token phone door (context awareness A2).

GET  /phone/v1/screens/triggers   the list, supported when_kinds, the ladder level and the caps
POST /phone/v1/settings/triggers  {action: add|update|on|off|delete|approve|decline|level|new_address, ...}

A "webhook" trigger (when_kind "webhook", when {}) is called at POST /hook/v1/<secret> (core/rivia_hook_app.py).
Its secret is in the reply of add and new_address ONLY, as "address": {"id", "path"}; it is never in a list or any
later reply (only its hash is stored).

App only (door app_button). Rivia's door never reaches these routes: they are not in her tool registry, and
the ladder level (trigger_level) can be moved only from here, by Jordan (S6)."""
import asyncio

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

import rivia_triggers as triggers
from rivia_phone_paths import ALL_METHODS

SCREEN_PATH = "/phone/v1/screens/triggers"
SETTINGS_PATH = "/phone/v1/settings/triggers"
DOOR = "app_button"
ACTIONS = ("add", "update", "on", "off", "delete", "approve", "decline", "level", "new_address")
_STATUS_FOR = {"not_found": 404, "wrong_state": 409, "unavailable": 503, "not_allowed": 403}


def _error(code, message):
    return {"ok": False, "code": code, "error": message}


def _cooldown_s(body):
    """Accept cooldown_s, or cooldown_min from the app. None when neither is sent."""
    if "cooldown_s" in body and "cooldown_min" in body:
        raise triggers.TriggerError("bad_request", "send cooldown_s or cooldown_min, not both")
    if "cooldown_s" in body:
        return body["cooldown_s"]
    if "cooldown_min" in body:
        minutes = body["cooldown_min"]
        if type(minutes) is not int:
            raise triggers.TriggerError("bad_request", "cooldown_min must be a whole number of minutes")
        return minutes * 60
    return None


def handle_get(*, door=DOOR, now=None):
    if door != DOOR:
        return 403, _error("not_allowed", "app only")
    return 200, triggers.screen(now)


def handle_post(body, *, door=DOOR, now=None):
    if door != DOOR:
        return 403, _error("not_allowed", "app only")
    if not isinstance(body, dict) or body.get("action") not in ACTIONS:
        return 400, _error("bad_request", "send an action: " + ", ".join(ACTIONS))
    action = body["action"]
    allowed = {
        "add": {"action", "name", "when_kind", "when", "then_text", "cooldown_s", "cooldown_min"},
        "update": {"action", "id", "name", "when_kind", "when", "then_text", "cooldown_s", "cooldown_min"},
        "level": {"action", "level"},
    }.get(action, {"action", "id"})
    if body.keys() - allowed:
        return 400, _error("bad_request", "unknown field for %s: %s" % (action, ", ".join(sorted(body.keys() - allowed))))
    address = None
    try:
        if action == "add":
            # Jordan writes it himself, so it is his and it is on at once.
            made = triggers.add(body.get("name"), body.get("when_kind"), body.get("when"), body.get("then_text"),
                         author="jordan", status="active", cooldown_s=_cooldown_s(body), now=now)
            if made.get("secret"):
                address = {"id": made["id"], "path": "/hook/v1/" + made["secret"]}
        elif action == "update":
            changes = {k: v for k, v in body.items() if k in ("name", "when_kind", "when", "then_text")}
            cooldown = _cooldown_s(body)
            if cooldown is not None:
                changes["cooldown_s"] = cooldown
            triggers.update(body.get("id"), changes, now=now)
        elif action == "new_address":
            made = triggers.new_address(body.get("id"), now=now)
            address = {"id": made["id"], "path": "/hook/v1/" + made["secret"]}
        elif action == "delete":
            triggers.delete(body.get("id"))
        elif action == "level":
            triggers.set_level(body.get("level"), door=door)
        else:
            triggers.set_status(body.get("id"), action, now=now)
    except triggers.TriggerError as exc:
        return _STATUS_FOR.get(exc.code, 400), _error(exc.code, str(exc))
    reply = triggers.screen(now)
    if address is not None:
        reply["address"] = address   # the one and only time the secret is shown
    return 200, reply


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
