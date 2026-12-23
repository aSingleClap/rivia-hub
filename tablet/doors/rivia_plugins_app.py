# rivia_plugins_app.py (doors): the phone app's plain HTTP routes for plugins (T170).
#
#   GET  /phone/v1/screens/plugins   every plugin: {name, label, about, on, state ("off" | "ready" | "needs" | "refused"),
#                       state_text ("on", "off", "needs: calendar"), needs, tools [{name, summary, available, needs}],
#                       skills, routines, examples, valid, problems}. Refused plugins come last with their problems.
#   POST /phone/v1/settings/plugins  {"action": "on" | "off", "name": "sample"}   200 with the same body as GET after the change;
#                       400 bad_request / bad_value, 404 unknown_plugin, 409 refused (a refused plugin can't be switched on).
#
# Plain HTTP behind the app token, never an MCP tool, never in /rivia/v1/mcp's tools/list. The write uses door
# "app_button" (Gemini and the admin token can't reach it). Switching a plugin on grants nothing: tools keep their own
# levels, cards and rules, and every skill, routine and connector keeps its own switch.
import json

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

import rivia_plugins as bundles
import rivia_toggles as toggles

SCREEN_PATH = "/phone/v1/screens/plugins"
SETTINGS_PATH = "/phone/v1/settings/plugins"
DOOR = "app_button"
MAX_BODY = 1024
ACTIONS = ("on", "off")
ALL_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]


def _err(status, code, msg):
    return JSONResponse({"ok": False, "code": code, "error": msg}, status_code=status)


def handle_post(body):
    """One switch change, already parsed. Returns (status, reply)."""
    if not isinstance(body, dict) or set(body) != {"action", "name"}:
        return 400, {"ok": False, "code": "bad_request", "error": "send action (on or off) and name"}
    action, name = body["action"], body["name"]
    if not isinstance(action, str) or action not in ACTIONS:
        return 400, {"ok": False, "code": "bad_value", "error": "action must be on or off"}
    if not isinstance(name, str) or not bundles.NAME_RE.match(name):
        return 400, {"ok": False, "code": "bad_value", "error": "send a valid plugin name"}
    bundles.ensure_loaded()
    known = {r["name"]: r for r in bundles.status()}
    rec = known.get(name)
    if rec is None:
        return 404, {"ok": False, "code": "unknown_plugin", "error": "there's no plugin called %s" % name}
    if not rec["valid"]:
        if action == "on":
            return 409, {"ok": False, "code": "refused", "error": "the %s plugin was refused, so it can't be switched on" % name}
        return 200, bundles.screen()
    try:
        toggles.set_switch("plugin.%s" % name, action == "on", door=DOOR)
    except toggles.ToggleError as e:
        return e.status, {"ok": False, "code": e.code, "error": str(e)}
    return 200, bundles.screen()


async def screen(request: Request):
    if request.method not in ("GET", "HEAD"):
        return _err(405, "method_not_allowed", "use GET")
    try:
        return JSONResponse(bundles.screen())
    except Exception as e:  # noqa: BLE001  (a broken plugin must not take the server down)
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
        status, reply = handle_post(body)
        return JSONResponse(reply, status_code=status)
    except OSError as e:  # the file couldn't be written: nothing changed, the old file is intact
        return _err(500, "write_failed", "the switch couldn't be saved (%s); nothing changed" % type(e).__name__)
    except Exception as e:  # noqa: BLE001
        return _err(500, "internal", type(e).__name__)


def routes():
    """What rivia_server hands build_app beside the other phone routes. Every method lands here (405 for the rest) so
    none falls through to the MCP mounts."""
    return [Route(SCREEN_PATH, screen, methods=ALL_METHODS), Route(SETTINGS_PATH, settings, methods=ALL_METHODS)]
