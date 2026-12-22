"""Projects screen and settings for the app-token phone door (Wishlist 6, T168).

GET  /phone/v1/screens/projects   every project with its memory count and active memories
POST /phone/v1/settings/projects  {action: add|rename|summary|merge|move_key|pause|done|reopen|delete, ...}

App only (door app_button). Deleting or merging a project never deletes a memory.
Plain routes behind the app token, never MCP tools, so Gemini can't reach them."""
import asyncio

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

import rivia_projects as projects
from rivia_phone_paths import ALL_METHODS

SCREEN_PATH = "/phone/v1/screens/projects"
SETTINGS_PATH = "/phone/v1/settings/projects"
DOOR = "app_button"
ACTIONS = ("add", "rename", "summary", "merge", "move_key", "pause", "done", "reopen", "delete")

_ALLOWED_FIELDS = {
    "add": {"action", "name", "summary", "keys"},
    "rename": {"action", "id", "name"},
    "summary": {"action", "id", "summary"},
    "merge": {"action", "source_id", "target_id"},
    "move_key": {"action", "key", "from_id", "to_id"},
    "pause": {"action", "id"},
    "done": {"action", "id"},
    "reopen": {"action", "id"},
    "delete": {"action", "id"},
}
_STATUS_FOR = {
    "not_found": 404,
    "duplicate": 409,
    "not_allowed": 403,
    "limit_reached": 400,
    "bad_value": 400,
    "bad_request": 400,
}


def _error(code, message):
    return {"ok": False, "code": code, "error": message}


def handle_get(*, door=DOOR):
    if door != DOOR:
        return 403, _error("not_allowed", "app only")
    return 200, projects.screen()


def handle_post(body, *, door=DOOR, now=None):
    if door != DOOR:
        return 403, _error("not_allowed", "app only")
    if not isinstance(body, dict) or body.get("action") not in ACTIONS:
        return 400, _error("bad_request", "send an action: " + ", ".join(ACTIONS))
    action = body["action"]
    extra = set(body) - _ALLOWED_FIELDS[action]
    if extra:
        return 400, _error("bad_request", "unknown field for %s: %s" % (action, ", ".join(sorted(extra))))
    try:
        if action == "add":
            pid = projects.add_project(
                body.get("name"),
                summary=body.get("summary", ""),
                keys=body.get("keys"),
                now=now,
            )
        elif action == "rename":
            pid = projects.rename_project(body.get("id"), body.get("name"))
        elif action == "summary":
            pid = projects.update_summary(body.get("id"), body.get("summary"))
        elif action == "merge":
            pid = projects.merge_projects(body.get("source_id"), body.get("target_id"))
        elif action == "move_key":
            pid = projects.move_key(
                body.get("key"),
                from_id=body.get("from_id"),
                to_id=body.get("to_id"),
            )
        elif action == "pause":
            pid = projects.set_status(body.get("id"), "paused", now=now)
        elif action == "done":
            pid = projects.set_status(body.get("id"), "done", now=now)
        elif action == "reopen":
            pid = projects.set_status(body.get("id"), "active", now=now)
        else:
            pid = projects.delete_project(body.get("id"))
    except projects.ProjectError as exc:
        return _STATUS_FOR.get(exc.code, 400), _error(exc.code, str(exc))
    reply = projects.screen()
    reply["id"] = pid
    reply["action"] = action
    return 200, reply


async def screen(request: Request):
    if request.method not in ("GET", "HEAD"):
        return JSONResponse(_error("method_not_allowed", "use GET"), status_code=405)
    try:
        status, reply = await asyncio.to_thread(handle_get)
    except Exception as exc:  # noqa: BLE001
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
    except Exception as exc:  # noqa: BLE001
        return JSONResponse(_error("internal", type(exc).__name__), status_code=500)
    return JSONResponse(reply, status_code=status)


def routes():
    return [
        Route(SCREEN_PATH, screen, methods=ALL_METHODS),
        Route(SETTINGS_PATH, settings, methods=ALL_METHODS),
    ]
