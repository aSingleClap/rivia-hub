"""Follow-ups for the app-token phone door (wishlist 5+29: topics, promises, morning check-in, mutes).

GET  /phone/v1/screens/followups   topics, promises, morning check-in setting, mutes and daily caps
POST /phone/v1/settings/followups  {action: add|update|done|drop|mute|unmute|delete|settings, ...}

App only (door app_button). Plain HTTP routes, never MCP tools.
"""
import asyncio

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

import rivia_followups as followups
from rivia_phone_paths import ALL_METHODS

SCREEN_PATH = "/phone/v1/screens/followups"
SETTINGS_PATH = "/phone/v1/settings/followups"
DOOR = "app_button"
ACTIONS = ("add", "update", "done", "drop", "mute", "unmute", "delete", "settings")
_STATUS_FOR = {"not_found": 404, "wrong_state": 409, "unavailable": 503, "not_allowed": 403}


def _error(code, message):
    return {"ok": False, "code": code, "error": message}


def _due_arg(body):
    """Accept due_at or due_date, not both. Returns (present_bool, value)."""
    if "due_at" in body and "due_date" in body:
        raise followups.FollowupError("bad_request", "send due_at or due_date, not both")
    if "due_at" in body:
        return True, body["due_at"]
    if "due_date" in body:
        return True, body["due_date"]
    return False, None


def handle_get(*, door=DOOR, now=None):
    if door != DOOR:
        return 403, _error("not_allowed", "app only")
    return 200, followups.screen(now=now)


def handle_post(body, *, door=DOOR, now=None):
    if door != DOOR:
        return 403, _error("not_allowed", "app only")
    if not isinstance(body, dict) or body.get("action") not in ACTIONS:
        return 400, _error("bad_request", "send an action: " + ", ".join(ACTIONS))
    action = body["action"]
    allowed = {
        "add": {"action", "kind", "text", "due_at", "due_date", "every_days"},
        "update": {"action", "id", "text", "due_at", "due_date", "every_days"},
        "done": {"action", "id"},
        "drop": {"action", "id"},
        "mute": {"action", "id", "kind", "duration"},
        "unmute": {"action", "id", "kind"},
        "delete": {"action", "id"},
        "settings": {"action", "checkin_on"},
    }[action]
    extra = body.keys() - allowed
    if extra:
        return 400, _error("bad_request", "unknown field for %s: %s" % (action, ", ".join(sorted(extra))))
    try:
        if action == "add":
            _, due = _due_arg(body)
            kind = body.get("kind", "topic")
            followups.add(
                kind,
                body.get("text"),
                due_at=due,
                every_days=body.get("every_days"),
                author="jordan",
                now=now,
            )
        elif action == "update":
            changes = {}
            if "text" in body:
                changes["text"] = body["text"]
            has_due, due = _due_arg(body)
            if has_due:
                changes["due_at"] = due
            if "every_days" in body:
                changes["every_days"] = body["every_days"]
            followups.update(body.get("id"), changes, now=now)
        elif action in ("done", "drop"):
            followups.close(body.get("id"), action, now=now)
        elif action == "mute":
            has_id = "id" in body and body["id"] is not None
            has_kind = "kind" in body and body["kind"] is not None
            if has_id == has_kind:
                raise followups.FollowupError("bad_request", "send either id or kind to mute")
            if has_id:
                followups.mute_item(body["id"], body.get("duration"), now=now)
            else:
                followups.mute_kind(body["kind"], body.get("duration"), now=now)
        elif action == "unmute":
            has_id = "id" in body and body["id"] is not None
            has_kind = "kind" in body and body["kind"] is not None
            if has_id == has_kind:
                raise followups.FollowupError("bad_request", "send either id or kind to unmute")
            if has_id:
                followups.unmute_item(body["id"], now=now)
            else:
                followups.unmute_kind(body["kind"], now=now)
        elif action == "delete":
            followups.delete(body.get("id"), now=now)
        elif action == "settings":
            if "checkin_on" not in body:
                raise followups.FollowupError("bad_request", "send checkin_on (true or false)")
            followups.update_settings({"checkin_on": body["checkin_on"]}, now=now)
    except followups.FollowupError as exc:
        return _STATUS_FOR.get(exc.code, 400), _error(exc.code, str(exc))
    return 200, followups.screen(now=now)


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
