"""Notebooks for the app-token phone door (T169, contract coord/specs/w4-notebooks.md).

GET  /phone/v1/screens/notebooks               the list; ?id=N one notebook with its sources (no bodies);
                                               ?id=N&source=M that one source with its body
POST /phone/v1/settings/notebooks              {action: create|rename|about|archive|reopen|delete|add_source|
                                               rename_source|delete_source, ...}

App only (door app_button). Rivia's door never reaches these routes; her three tools (my_notebooks, search_notebook,
add_note) live in rivia_registry. The app sends text only; the tablet never fetches a link. No text is logged."""
import asyncio
import sys

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

import rivia_notebooks as nb
from rivia_phone_paths import ALL_METHODS

SCREEN_PATH = "/phone/v1/screens/notebooks"
SETTINGS_PATH = "/phone/v1/settings/notebooks"
DOOR = "app_button"
FIELDS = {
    "create": {"action", "name", "about"},
    "rename": {"action", "id", "name"},
    "about": {"action", "id", "about"},
    "archive": {"action", "id"},
    "reopen": {"action", "id"},
    "delete": {"action", "id", "confirm_name"},
    "add_source": {"action", "id", "kind", "title", "url", "body", "upload_id", "part", "parts"},
    "rename_source": {"action", "id", "source_id", "title"},
    "delete_source": {"action", "id", "source_id"},
}


def _error(code, message):
    return {"ok": False, "code": code, "error": message}


def _fail(exc):
    return nb.STATUS_FOR.get(exc.code, 400), _error(exc.code, str(exc))


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        raise nb.NotebookError("bad_request", "id must be a whole number")


def handle_get(params=None, *, door=DOOR):
    if door != DOOR:
        return 403, _error("not_allowed", "app only")
    params = params or {}
    try:
        if params.get("id") in (None, ""):
            return 200, nb.screen_list()
        source = params.get("source")
        return 200, nb.screen_one(_int(params["id"]), _int(source) if source not in (None, "") else None)
    except nb.NotebookError as exc:
        return _fail(exc)
    except (OverflowError, ValueError):
        return 400, _error("bad_request", "id must be a whole number")


def handle_post(body, *, door=DOOR, now=None):
    if door != DOOR:
        return 403, _error("not_allowed", "app only")
    if not isinstance(body, dict) or not isinstance(body.get("action"), str) or body["action"] not in FIELDS:
        return 400, _error("bad_request", "send an action: " + ", ".join(FIELDS))
    extra = body.keys() - FIELDS[body["action"]]
    if extra:
        return 400, _error("bad_request", "unknown field for %s: %s" % (body["action"], ", ".join(sorted(extra))))
    try:
        return 200, nb.act(body, now=now)
    except nb.NotebookError as exc:
        return _fail(exc)
    except (OverflowError, ValueError, TypeError) as exc:
        # Odd input lands here, but so would a bug of ours: leave a trace (the type only, never any text).
        sys.stderr.write("rivia notebooks: request refused (%s)\n" % type(exc).__name__)
        return 400, _error("bad_request", "a value in the request is not usable")


async def screen(request: Request):
    if request.method not in ("GET", "HEAD"):
        return JSONResponse(_error("method_not_allowed", "use GET"), status_code=405)
    try:
        status, reply = await asyncio.to_thread(handle_get, dict(request.query_params))
    except Exception as exc:  # noqa: BLE001  same 500 shape as the other phone doors; never any text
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
