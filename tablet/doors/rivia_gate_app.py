# rivia_gate_app.py: the phone app's door for the action gate (T159, contract coord/specs/w2-action-gate.md).
#
#   GET  /phone/v1/screens/gate    the kinds (policy, locked, floor), every listed tool (kind, level, what would happen
#                                  now in plain words), today's second-check count and cap, the problem if the settings
#                                  can't be read, and the last 20 decisions (tool + outcome + reason; never arguments).
#   POST /phone/v1/settings/gate   {"action": "kind" | "tool", "name": "<kind or tool>", "value": "<policy or level>",
#                                  "note": "optional"}   200 with the same body as GET after the change;
#                                  400 bad_request / unknown_tool; 403 locked (a locked kind can't be loosened).
#
# Same pattern as /phone/v1/screens/toggles: plain routes, never MCP tools, never in /rivia/v1/mcp's tools/list. Only app
# code holding the app token reaches them (the bearer gate in rivia_auth); every write passes the "app_button" door to
# rivia_action_gate, which refuses any other door. Rivia has no tool that changes any of it.
import json

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

import rivia_action_gate as gate

SCREEN_PATH = "/phone/v1/screens/gate"
SETTINGS_PATH = "/phone/v1/settings/gate"
DOOR = "app_button"
MAX_BODY = 4096
ALL_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]


def _err(status, code, msg):
    return JSONResponse({"ok": False, "code": code, "error": msg}, status_code=status)


def handle_post(body):
    """One change, already parsed. Returns (status, reply)."""
    if not isinstance(body, dict) or set(body) - {"action", "name", "value", "note"} \
            or not {"action", "name", "value"} <= set(body):
        return 400, {"ok": False, "code": "bad_request",
                     "error": "send action (kind or tool), name, value, and optionally note"}
    try:
        if body["action"] == "kind":
            return 200, gate.set_kind(body["name"], body["value"], door=DOOR, note=body.get("note"))
        if body["action"] == "tool":
            return 200, gate.set_tool(body["name"], body["value"], door=DOOR, note=body.get("note"))
    except gate.GateError as e:
        return e.status, {"ok": False, "code": e.code, "error": str(e)}
    return 400, {"ok": False, "code": "bad_request", "error": "action must be kind or tool"}


async def screen(request: Request):
    if request.method not in ("GET", "HEAD"):
        return _err(405, "method_not_allowed", "use GET")
    try:
        return JSONResponse(gate.view())
    except Exception as e:  # noqa: BLE001  (a broken file must not take the server down)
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
    except OSError as e:  # the file couldn't be written: nothing changed
        return _err(500, "write_failed", "the gate setting couldn't be saved (%s); nothing changed" % type(e).__name__)
    except Exception as e:  # noqa: BLE001
        return _err(500, "internal", type(e).__name__)


def routes():
    """What rivia_server hands build_app beside the other cards (the integrator wires it). Every method lands here (405
    for the rest) so none falls through to the MCP mounts."""
    return [Route(SCREEN_PATH, screen, methods=ALL_METHODS), Route(SETTINGS_PATH, settings, methods=ALL_METHODS)]
