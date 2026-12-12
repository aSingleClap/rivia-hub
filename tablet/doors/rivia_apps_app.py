# rivia_apps_app.py (doors): the phone app's plain HTTP routes for plug-and-play apps (Apps part 2).
#
#   GET  /phone/v1/screens/apps            installed/loaded apps, switch state, remember mode, Google scopes, tools, pending_count
#   GET  /phone/v1/screens/apps/pending    open acting-tool confirmations (expired ones marked expired on read)
#   POST /phone/v1/settings/apps           {"app", "remember"} or {"app", "tool", "unlocked"} (optional "note")
#   POST /phone/v1/settings/apps/confirm   {"id", "decision": "confirm"|"decline"} — completes a pending acting tool
#   POST /phone/v1/settings/apps/taint     {"source": "notification"|"outside_text"} — starts the 10-minute outside-text taint (never clears)
#
# Plain HTTP behind the app token, never MCP tools, never in /rivia/v1/mcp's tools/list.
# Every write uses door "app_button"; Gemini and admin tokens cannot reach these routes.
import asyncio
import json

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

import rivia_apps as apps
import rivia_apps_settings as apps_settings
import rivia_taint as taint_state

SCREEN_PATH = "/phone/v1/screens/apps"
PENDING_PATH = "/phone/v1/screens/apps/pending"
SETTINGS_PATH = "/phone/v1/settings/apps"
CONFIRM_PATH = "/phone/v1/settings/apps/confirm"
TAINT_PATH = "/phone/v1/settings/apps/taint"
DOOR = "app_button"
MAX_BODY = 2048
TAINT_MAX_BODY = 512
TAINT_SOURCES = frozenset({"notification", "outside_text"})  # fixed allow-list, never a pattern
ALL_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]


def _err(status, code, msg):
    return JSONResponse({"ok": False, "code": code, "error": msg}, status_code=status)


def handle_settings(body):
    """Set one app's remember setting or unlock/lock an acting tool (parsed body). Returns (status, reply)."""
    if not isinstance(body, dict) or "app" not in body:
        return 400, {
            "ok": False,
            "code": "bad_request",
            "error": "send app and either remember (none, note, or details) or tool + unlocked (true or false)",
        }
    keys = set(body)
    is_remember = "remember" in body and "tool" not in body and "unlocked" not in body
    is_unlock = "tool" in body and "unlocked" in body and "remember" not in body

    if is_remember and not (keys - {"app", "remember", "note"}):
        app_name = body["app"]
        remember = body["remember"]
        if not isinstance(app_name, str) or not apps_settings.APP_NAME_RE.match(app_name):
            return 400, {"ok": False, "code": "bad_request", "error": "send a valid app name"}
        if not isinstance(remember, str) or remember not in apps_settings.REMEMBER_VALUES:
            return 400, {"ok": False, "code": "bad_value", "error": "remember must be one of: none, note, details"}
        if not apps.is_loaded(app_name):
            return 404, {"ok": False, "code": "unknown_app", "error": "no loaded app called %s" % app_name}
        try:
            res = apps_settings.set_remember(
                app_name,
                remember,
                door=DOOR,
                default=apps.app_remember_default(app_name),
                note=body.get("note"),
            )
        except apps_settings.AppSettingsError as e:
            return e.status, {"ok": False, "code": e.code, "error": str(e)}
        return 200, {"ok": True, "app": res["app"], "remember": res["remember"], "changes": res["changes"]}

    if is_unlock and not (keys - {"app", "tool", "unlocked", "note"}):
        app_name = body["app"]
        tool_name = body["tool"]
        unlocked = body["unlocked"]
        if not isinstance(app_name, str) or not apps_settings.APP_NAME_RE.match(app_name):
            return 400, {"ok": False, "code": "bad_request", "error": "send a valid app name"}
        if not isinstance(tool_name, str) or not apps_settings.TOOL_NAME_RE.match(tool_name):
            return 400, {"ok": False, "code": "bad_request", "error": "send a valid tool name"}
        if not isinstance(unlocked, bool):
            return 400, {"ok": False, "code": "bad_value", "error": "unlocked must be true or false"}
        if not apps.is_loaded(app_name):
            return 404, {"ok": False, "code": "unknown_app", "error": "no loaded app called %s" % app_name}
        kind = apps.app_tool_kind(app_name, tool_name)
        if kind is None:
            return 404, {"ok": False, "code": "unknown_tool", "error": "app %s has no tool called %s" % (app_name, tool_name)}
        if kind != "acts":
            return 400, {"ok": False, "code": "not_acting_tool", "error": "%s is a read-only tool and is not lockable" % tool_name}
        try:
            res = apps_settings.set_unlocked(
                app_name,
                tool_name,
                unlocked,
                door=DOOR,
                note=body.get("note"),
            )
        except apps_settings.AppSettingsError as e:
            return e.status, {"ok": False, "code": e.code, "error": str(e)}
        return 200, {
            "ok": True,
            "app": res["app"],
            "tool": res["tool"],
            "unlocked": res["unlocked"],
            "changes": res["changes"],
        }

    return 400, {
        "ok": False,
        "code": "bad_request",
        "error": "send app and either remember (none, note, or details) or tool + unlocked (true or false)",
    }


def handle_confirm(body):
    """Confirm or decline one pending acting tool (parsed body). Returns (status, reply)."""
    if (
        not isinstance(body, dict)
        or set(body) - {"id", "decision"}
        or "id" not in body
        or "decision" not in body
    ):
        return 400, {"ok": False, "code": "bad_request", "error": "send id and decision (confirm or decline)"}
    return apps.decide_pending(body["id"], body["decision"], door=DOOR)


def handle_taint(body, *, door=DOOR, now=None):
    """Start the 10-minute outside-text taint for a source (never clears). Returns (status, reply)."""
    if door != DOOR:
        return 403, {"ok": False, "code": "not_allowed", "error": "only your app's button can mark outside text"}
    if not isinstance(body, dict) or set(body) != {"source"}:
        return 400, {
            "ok": False,
            "code": "bad_request",
            "error": "send only source (notification or outside_text)",
        }
    source = body["source"]
    if not isinstance(source, str) or source not in TAINT_SOURCES:
        return 400, {
            "ok": False,
            "code": "bad_value",
            "error": "source must be notification or outside_text",
        }
    at = taint_state.mark(source, now=now)
    return 200, {
        "ok": True,
        "tainted": True,
        "source": source,
        "at": at,
        "expires_at": at + taint_state.TTL_S,
    }


async def screen(request: Request):
    if request.method not in ("GET", "HEAD"):
        return _err(405, "method_not_allowed", "use GET")
    try:
        return JSONResponse(await asyncio.to_thread(apps.screen_view))
    except Exception as e:  # noqa: BLE001
        return _err(500, "internal", type(e).__name__)


async def pending(request: Request):
    if request.method not in ("GET", "HEAD"):
        return _err(405, "method_not_allowed", "use GET")
    try:
        items = await asyncio.to_thread(apps.list_pending)
        return JSONResponse({"ok": True, "pending": items})
    except Exception as e:  # noqa: BLE001
        return _err(500, "internal", type(e).__name__)


async def settings(request: Request):
    if request.method != "POST":
        return _err(405, "method_not_allowed", "use POST")
    try:
        raw = await request.body()
        if len(raw) > MAX_BODY:
            return _err(413, "too_big", "body is over %d bytes" % MAX_BODY)
        try:
            body = json.loads(raw or b"null")
        except ValueError:
            return _err(400, "bad_json", "body must be JSON")
        status, reply = await asyncio.to_thread(handle_settings, body)
        return JSONResponse(reply, status_code=status)
    except OSError as e:
        return _err(500, "write_failed", "the app setting couldn't be saved (%s); nothing changed" % type(e).__name__)
    except Exception as e:  # noqa: BLE001
        return _err(500, "internal", type(e).__name__)


async def confirm(request: Request):
    if request.method != "POST":
        return _err(405, "method_not_allowed", "use POST")
    try:
        raw = await request.body()
        if len(raw) > MAX_BODY:
            return _err(413, "too_big", "body is over %d bytes" % MAX_BODY)
        try:
            body = json.loads(raw or b"null")
        except ValueError:
            return _err(400, "bad_json", "body must be JSON")
        status, reply = await asyncio.to_thread(handle_confirm, body)
        return JSONResponse(reply, status_code=status)
    except Exception as e:  # noqa: BLE001
        return _err(500, "internal", type(e).__name__)


async def taint(request: Request):
    if request.method != "POST":
        return _err(405, "method_not_allowed", "use POST")
    try:
        raw = await request.body()
        if len(raw) > TAINT_MAX_BODY:
            return _err(413, "too_big", "body is over %d bytes" % TAINT_MAX_BODY)
        try:
            body = json.loads(raw or b"null")
        except ValueError:
            return _err(400, "bad_json", "body must be JSON")
        status, reply = await asyncio.to_thread(handle_taint, body, door=DOOR)
        return JSONResponse(reply, status_code=status)
    except Exception as e:  # noqa: BLE001
        return _err(500, "internal", type(e).__name__)


def routes():
    """What rivia_server hands build_app beside the other phone route groups. Every method lands here
    (405 for disallowed methods) so none falls through to the MCP mounts."""
    return [
        Route(SCREEN_PATH, screen, methods=ALL_METHODS),
        Route(PENDING_PATH, pending, methods=ALL_METHODS),
        Route(SETTINGS_PATH, settings, methods=ALL_METHODS),
        Route(CONFIRM_PATH, confirm, methods=ALL_METHODS),
        Route(TAINT_PATH, taint, methods=ALL_METHODS),
    ]
