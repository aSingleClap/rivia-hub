# rivia_connectors_app.py (doors): the phone app's plain HTTP routes for plug-and-play connectors.
#
#   GET  /phone/v1/screens/connectors            installed/loaded connectors, switch state, remember mode, Google scopes, depends/depends_met/missing, tools, pending_count
#   GET  /phone/v1/screens/connectors/pending    open acting-tool confirmations (expired ones marked expired on read)
#   POST /phone/v1/settings/connectors           {"connector", "remember"} or {"connector", "tool", "unlocked"} (optional "note")
#   POST /phone/v1/settings/connectors/confirm   {"id", "decision": "confirm"|"decline"} — completes a pending acting tool
#   POST /phone/v1/settings/connectors/taint     {"source": "notification"|"outside_text"} — starts the 10-minute outside-text taint (never clears)
#   POST /phone/v1/turn/notifications_note       {"count", "apps", "at"?} — starts notification taint and logs a note-only tool row
#   POST /phone/v1/turn/presence                 {"live": bool, "audio_on": bool} — stores phone presence in memory for 2 minutes (<=256 bytes)
#   GET  /phone/v1/screens/connector_rules?connector=C — connector rules, pending suggestions and last 20 log rows (or all connector counts)
#   POST /phone/v1/settings/connector_rules      {"action", "connector", "id"?, "kind"?, "text"?, "check"?, "note"?}
#   POST /phone/v1/settings/connector_rules/suggestion — {"connector", "id", "decision": "accept"|"decline"}
#   GET  /phone/v1/screens/blueprints            Rivia's blueprint requests with gates and status
#   POST /phone/v1/settings/blueprints           {"id", "decision": "approve"|"decline", "note"?} (door app_button)
#   GET  /phone/v1/screens/approvals             blueprints and goal suggestions waiting for Jordan
#
# Plain HTTP behind the app token, never MCP tools, never in /rivia/v1/mcp's tools/list.
# Every write uses door "app_button"; Gemini and admin tokens cannot reach these routes.
import asyncio
import json
import math
import re

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

import rivia_builder as builder
import rivia_connector_settings as connector_settings
import rivia_connectors as connectors
import rivia_routines as routines
import rivia_rules as rules
import rivia_taint as taint_state

SCREEN_PATH = "/phone/v1/screens/connectors"
PENDING_PATH = "/phone/v1/screens/connectors/pending"
SETTINGS_PATH = "/phone/v1/settings/connectors"
CONFIRM_PATH = "/phone/v1/settings/connectors/confirm"
TAINT_PATH = "/phone/v1/settings/connectors/taint"
NOTIFICATIONS_NOTE_PATH = "/phone/v1/turn/notifications_note"
PRESENCE_PATH = "/phone/v1/turn/presence"
TALK_PATH = "/phone/v1/turn/talk"
CONNECTOR_RULES_SCREEN_PATH = "/phone/v1/screens/connector_rules"
CONNECTOR_RULES_SETTINGS_PATH = "/phone/v1/settings/connector_rules"
CONNECTOR_RULES_SUGGESTION_PATH = "/phone/v1/settings/connector_rules/suggestion"
BLUEPRINTS_SCREEN_PATH = "/phone/v1/screens/blueprints"
BLUEPRINTS_SETTINGS_PATH = "/phone/v1/settings/blueprints"
DOOR = "app_button"
MAX_BODY = 2048
TAINT_MAX_BODY = 512
PRESENCE_MAX_BODY = 256
RULES_MAX_BODY = 4096
BLUEPRINTS_MAX_BODY = 32768
TAINT_SOURCES = frozenset({"notification", "outside_text"})  # fixed allow-list, never a pattern
NOTIF_MAX_COUNT = 200
NOTIF_MAX_APPS = 8
NOTIF_APP_LABEL_RE = re.compile(r"[A-Za-z0-9 .&'-]{1,40}")
ALL_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]


def _err(status, code, msg):
    return JSONResponse({"ok": False, "code": code, "error": msg}, status_code=status)


def handle_settings(body):
    """Set one connector's remember setting or unlock/lock an acting tool (parsed body). Returns (status, reply)."""
    if not isinstance(body, dict) or "connector" not in body:
        return 400, {
            "ok": False,
            "code": "bad_request",
            "error": "send connector and either remember (none, note, or details) or tool + unlocked (true or false)",
        }
    keys = set(body)
    is_remember = "remember" in body and "tool" not in body and "unlocked" not in body
    is_unlock = "tool" in body and "unlocked" in body and "remember" not in body

    if is_remember and not (keys - {"connector", "remember", "note"}):
        connector_name = body["connector"]
        remember = body["remember"]
        if not isinstance(connector_name, str) or not connector_settings.CONNECTOR_NAME_RE.match(connector_name):
            return 400, {"ok": False, "code": "bad_request", "error": "send a valid connector name"}
        if not isinstance(remember, str) or remember not in connector_settings.REMEMBER_VALUES:
            return 400, {"ok": False, "code": "bad_value", "error": "remember must be one of: none, note, details"}
        if not connectors.is_loaded(connector_name):
            return 404, {"ok": False, "code": "unknown_connector", "error": "no loaded connector called %s" % connector_name}
        try:
            res = connector_settings.set_remember(
                connector_name,
                remember,
                door=DOOR,
                default=connectors.connector_remember_default(connector_name),
                note=body.get("note"),
            )
        except connector_settings.ConnectorSettingsError as e:
            return e.status, {"ok": False, "code": e.code, "error": str(e)}
        return 200, {"ok": True, "connector": res["connector"], "remember": res["remember"], "changes": res["changes"]}

    if is_unlock and not (keys - {"connector", "tool", "unlocked", "note"}):
        connector_name = body["connector"]
        tool_name = body["tool"]
        unlocked = body["unlocked"]
        if not isinstance(connector_name, str) or not connector_settings.CONNECTOR_NAME_RE.match(connector_name):
            return 400, {"ok": False, "code": "bad_request", "error": "send a valid connector name"}
        if not isinstance(tool_name, str) or not connector_settings.TOOL_NAME_RE.match(tool_name):
            return 400, {"ok": False, "code": "bad_request", "error": "send a valid tool name"}
        if not isinstance(unlocked, bool):
            return 400, {"ok": False, "code": "bad_value", "error": "unlocked must be true or false"}
        if not connectors.is_loaded(connector_name):
            return 404, {"ok": False, "code": "unknown_connector", "error": "no loaded connector called %s" % connector_name}
        kind = connectors.connector_tool_kind(connector_name, tool_name)
        if kind is None:
            return 404, {"ok": False, "code": "unknown_tool", "error": "connector %s has no tool called %s" % (connector_name, tool_name)}
        if kind != "acts":
            return 400, {"ok": False, "code": "not_acting_tool", "error": "%s is a read-only tool and is not lockable" % tool_name}
        try:
            res = connector_settings.set_unlocked(
                connector_name,
                tool_name,
                unlocked,
                door=DOOR,
                note=body.get("note"),
            )
        except connector_settings.ConnectorSettingsError as e:
            return e.status, {"ok": False, "code": e.code, "error": str(e)}
        return 200, {
            "ok": True,
            "connector": res["connector"],
            "tool": res["tool"],
            "unlocked": res["unlocked"],
            "changes": res["changes"],
        }

    return 400, {
        "ok": False,
        "code": "bad_request",
        "error": "send connector and either remember (none, note, or details) or tool + unlocked (true or false)",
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
    return connectors.decide_pending(body["id"], body["decision"], door=DOOR)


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


def handle_notifications_note(body, *, door=DOOR, now=None):
    """Start the 10-minute notification taint and write one note-only tool row when Layer 9 is on.
    Accepts only count (0..200), apps (up to 8 short labels) and optional at (ms). Never accepts text or senders."""
    if door != DOOR:
        return 403, {"ok": False, "code": "not_allowed", "error": "only your app's button can log notifications"}
    if not isinstance(body, dict) or set(body) - {"count", "apps", "at"} or "count" not in body or "apps" not in body:
        return 400, {
            "ok": False,
            "code": "bad_request",
            "error": "send count, apps, and optionally at only",
        }
    count = body["count"]
    if isinstance(count, bool) or not isinstance(count, int) or count < 0 or count > NOTIF_MAX_COUNT:
        return 400, {
            "ok": False,
            "code": "bad_value",
            "error": "count must be an integer from 0 to %d" % NOTIF_MAX_COUNT,
        }
    raw_apps = body["apps"]
    if not isinstance(raw_apps, list) or len(raw_apps) > NOTIF_MAX_APPS:
        return 400, {
            "ok": False,
            "code": "bad_value",
            "error": "apps must be a list of at most %d labels" % NOTIF_MAX_APPS,
        }
    clean_apps = []
    for item in raw_apps:
        if not isinstance(item, str) or not NOTIF_APP_LABEL_RE.fullmatch(item) or not item.strip():
            return 400, {
                "ok": False,
                "code": "bad_value",
                "error": "each app label must be 1 to 40 letters, digits, spaces, . & ' or -",
            }
        label = " ".join(item.split())
        if label not in clean_apps:
            clean_apps.append(label)
    has_at = "at" in body
    if has_at:
        raw_at = body["at"]
        if isinstance(raw_at, bool) or not isinstance(raw_at, (int, float)) or not math.isfinite(raw_at) or raw_at < 0:
            return 400, {
                "ok": False,
                "code": "bad_value",
                "error": "at must be a timestamp in milliseconds",
            }

    # Always start the notification taint window, even when Layer 9 day logging is off.
    taint_state.mark("notification", now=now)

    if clean_apps:
        text = "checked your notifications: %d from %s" % (count, ", ".join(clean_apps))
    else:
        text = "checked your notifications: %d" % count

    import rivia_memory as memory
    cur_now = taint_state._now(now)
    row_at = None
    if has_at:
        import rivia_reading as reading
        row_at = reading.trust_ms(body["at"], cur_now)
    logged = bool(memory.log_tool(
        connector="notifications",
        tool="recent_notifications",
        text=text,
        meta={"untrusted": True, "note_only": True},
        now=row_at if row_at is not None else cur_now,
    ))
    return 200, {"ok": True, "tainted": True, "logged": logged}


def _screen_with_permissions():
    """screen_view plus what the saved Google token still lacks (T171), so the app asks Google for the permissions in
    one step. What is missing stands in missing_permissions, by connector. missing_scopes is what the app asks Google
    for (besides its base set), and a new sign-in holds only what was asked for: so as soon as one is missing it names
    all that are needed. With the missing one alone the new sign-in would hold less than the saved one, and login()
    keeps the fuller one (Jordan, Dec 24: he approved Scripts, and nothing changed). Never fails the screen."""
    out = connectors.screen_view()
    try:
        import rivia_google as google
        out.update(google.permissions_payload())
        if out["missing_scopes"]:
            out["missing_scopes"] = list(out["needed_scopes"])
        out["google_signed_in"] = bool(google.granted_scopes())
    except Exception:  # noqa: BLE001
        pass
    return out


async def screen(request: Request):
    if request.method not in ("GET", "HEAD"):
        return _err(405, "method_not_allowed", "use GET")
    try:
        return JSONResponse(await asyncio.to_thread(_screen_with_permissions))
    except Exception as e:  # noqa: BLE001
        return _err(500, "internal", type(e).__name__)


async def pending(request: Request):
    if request.method not in ("GET", "HEAD"):
        return _err(405, "method_not_allowed", "use GET")
    try:
        items = await asyncio.to_thread(connectors.list_pending)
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
        return _err(500, "write_failed", "the connector setting couldn't be saved (%s); nothing changed" % type(e).__name__)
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


async def notifications_note(request: Request):
    if request.method != "POST":
        return _err(405, "method_not_allowed", "use POST")
    body = None
    try:
        raw = await request.body()
        if len(raw) > TAINT_MAX_BODY:
            return _err(413, "too_big", "body is over %d bytes" % TAINT_MAX_BODY)
        try:
            body = json.loads(raw or b"null")
        except ValueError:
            return _err(400, "bad_json", "body must be JSON")
        status, reply = await asyncio.to_thread(handle_notifications_note, body, door=DOOR)
        return JSONResponse(reply, status_code=status)
    except Exception as e:  # noqa: BLE001
        return _err(500, "internal", type(e).__name__)
    finally:
        if isinstance(body, dict):
            body.clear()


def handle_connector_rules_settings(body, *, door=DOOR, now=None):
    """Add, edit, disable, enable or delete a connector rule (Jordan only, door 'app_button'). Returns (status, reply)."""
    if door != DOOR:
        return 403, {"ok": False, "code": "not_allowed", "error": "only Jordan's app can change rules"}
    allowed = {"action", "connector", "id", "kind", "text", "check", "note"}
    if not isinstance(body, dict):
        return 400, {"ok": False, "code": "bad_request", "error": "send a JSON object with action and connector"}
    extra = sorted(set(body) - allowed)
    if extra:
        return 400, {"ok": False, "code": "bad_request", "error": "unknown key(s): %s" % ", ".join(extra)}
    if "action" not in body or "connector" not in body:
        return 400, {"ok": False, "code": "bad_request", "error": "send action and connector"}

    action = body["action"]
    connector = body["connector"]
    if not isinstance(action, str) or action not in rules.ACTIONS:
        return 400, {"ok": False, "code": "bad_request", "error": "action must be add, edit, disable, enable or delete"}

    if action == "add":
        if "id" in body:
            return 400, {"ok": False, "code": "bad_request", "error": "add does not accept id"}
        if "kind" not in body or "text" not in body:
            return 400, {"ok": False, "code": "bad_request", "error": "add requires kind and text"}
    elif action == "edit":
        if "id" not in body:
            return 400, {"ok": False, "code": "bad_request", "error": "edit requires id"}
        if not ({"kind", "text", "check"} & set(body)):
            return 400, {"ok": False, "code": "bad_request", "error": "edit requires at least one of kind, text or check"}
    else:  # disable, enable, delete
        bad_keys = sorted(set(body) - {"action", "connector", "id", "note"})
        if bad_keys:
            return 400, {"ok": False, "code": "bad_request", "error": "%s does not accept %s" % (action, ", ".join(bad_keys))}
        if "id" not in body:
            return 400, {"ok": False, "code": "bad_request", "error": "%s requires id" % action}

    try:
        res = rules.write_rule(
            connector,
            action,
            rule_id=body.get("id"),
            kind=body.get("kind"),
            text=body.get("text"),
            check=body.get("check"),
            by=door,
            note=body.get("note"),
            now=now,
        )
    except rules.RuleError as e:
        return e.status, {"ok": False, "code": e.code, "error": str(e)}

    owner = rules._owner_fields(connector)
    if action == "delete":
        return 200, {"ok": True, "action": "delete", **owner, "id": body["id"]}
    return 200, {"ok": True, "action": action, **owner, "rule": res}


def handle_connector_rules_suggestion(body, *, door=DOOR, now=None):
    """Accept or decline a pending rule suggestion (Jordan only, door 'app_button'). Returns (status, reply)."""
    if door != DOOR:
        return 403, {"ok": False, "code": "not_allowed", "error": "only Jordan's app can decide rule suggestions"}
    if not isinstance(body, dict) or set(body) != {"connector", "id", "decision"}:
        return 400, {
            "ok": False,
            "code": "bad_request",
            "error": "send only connector, id and decision (accept or decline)",
        }
    try:
        res = rules.decide_suggestion(body["connector"], body["id"], body["decision"], by=door, now=now)
    except rules.RuleError as e:
        return e.status, {"ok": False, "code": e.code, "error": str(e)}
    out = {"ok": True}
    out.update(res)
    return 200, out


async def connector_rules_screen(request: Request):
    if request.method not in ("GET", "HEAD"):
        return _err(405, "method_not_allowed", "use GET")
    try:
        extra_q = sorted(set(request.query_params.keys()) - {"connector"})
        if extra_q:
            return _err(400, "bad_request", "unknown query parameter(s): %s" % ", ".join(extra_q))
        connector = None
        if "connector" in request.query_params:
            raw_c = request.query_params.get("connector")
            if not raw_c or not raw_c.strip():
                return _err(400, "bad_request", "connector query parameter must not be empty")
            connector = raw_c.strip()
        data = await asyncio.to_thread(rules.screen_view, connector)
        return JSONResponse(data)
    except rules.RuleError as e:
        return _err(e.status, e.code, str(e))
    except Exception as e:  # noqa: BLE001
        return _err(500, "internal", type(e).__name__)


async def connector_rules_settings(request: Request):
    if request.method != "POST":
        return _err(405, "method_not_allowed", "use POST")
    try:
        raw = await request.body()
        if len(raw) > RULES_MAX_BODY:
            return _err(413, "too_big", "body is over %d bytes" % RULES_MAX_BODY)
        try:
            body = json.loads(raw or b"null")
        except ValueError:
            return _err(400, "bad_json", "body must be JSON")
        status, reply = await asyncio.to_thread(handle_connector_rules_settings, body, door=DOOR)
        return JSONResponse(reply, status_code=status)
    except OSError as e:
        return _err(500, "write_failed", "the rule change couldn't be saved (%s); nothing changed" % type(e).__name__)
    except Exception as e:  # noqa: BLE001
        return _err(500, "internal", type(e).__name__)


async def connector_rules_suggestion(request: Request):
    if request.method != "POST":
        return _err(405, "method_not_allowed", "use POST")
    try:
        raw = await request.body()
        if len(raw) > RULES_MAX_BODY:
            return _err(413, "too_big", "body is over %d bytes" % RULES_MAX_BODY)
        try:
            body = json.loads(raw or b"null")
        except ValueError:
            return _err(400, "bad_json", "body must be JSON")
        status, reply = await asyncio.to_thread(handle_connector_rules_suggestion, body, door=DOOR)
        return JSONResponse(reply, status_code=status)
    except OSError as e:
        return _err(500, "write_failed", "the suggestion decision couldn't be saved (%s)" % type(e).__name__)
    except Exception as e:  # noqa: BLE001
        return _err(500, "internal", type(e).__name__)


async def jobs_screen(request: Request):
    if request.method not in ("GET", "HEAD"):
        return _err(405, "method_not_allowed", "use GET")
    try:
        import rivia_jobs
        return JSONResponse(await asyncio.to_thread(rivia_jobs.screen))
    except Exception as exc:
        return _err(500, "internal", type(exc).__name__)


async def jobs_settings(request: Request):
    if request.method != "POST":
        return _err(405, "method_not_allowed", "use POST")
    try:
        import rivia_jobs
        raw = await request.body()
        if len(raw) > RULES_MAX_BODY:
            return _err(413, "too_big", "job is too large")
        reply = await asyncio.to_thread(rivia_jobs.settings, json.loads(raw), door=DOOR)
        return JSONResponse(reply)
    except ValueError as exc:
        return _err(400, "bad_job", str(exc))
    except Exception as exc:
        return _err(500, "internal", type(exc).__name__)


def handle_blueprints_settings(body, *, door=DOOR, now=None):
    """Record Jordan's decision on a blueprint. Returns (status, reply)."""
    if door != DOOR:
        return 403, {"ok": False, "code": "not_allowed", "error": "only Jordan's app can decide blueprint requests"}
    if not isinstance(body, dict):
        return 400, {"ok": False, "code": "bad_request", "error": "send a JSON object with id and decision"}
    if body.get("action") == "edit":
        fields = {"goal", "his_answers", "pieces", "hard_rules", "soft_rules"}
        if set(body) != fields | {"action", "id", "version"}:
            return 400, {"ok": False, "code": "bad_request", "error": "Send the plan version and its edited fields."}
        try:
            return 200, builder.edit_request(body["id"], body["version"], {key: body[key] for key in fields},
                                             door=door, now=now)
        except builder.BuilderError as e:
            return e.status, {"ok": False, "code": e.code, "error": str(e)}
    extra = sorted(set(body) - {"id", "decision", "note"})
    if extra:
        return 400, {"ok": False, "code": "bad_request", "error": "unknown key(s): %s" % ", ".join(extra)}
    if "id" not in body or "decision" not in body:
        return 400, {"ok": False, "code": "bad_request", "error": "send id and decision"}
    try:
        res = builder.decide_request(body["id"], body["decision"], door=door, note=body.get("note"), now=now)
    except builder.BuilderError as e:
        return e.status, {"ok": False, "code": e.code, "error": str(e)}
    out = {"ok": True}
    out.update(res)
    return 200, out


async def approvals_screen(request: Request):
    if request.method not in ("GET", "HEAD"):
        return _err(405, "method_not_allowed", "use GET")
    try:
        import rivia_approval_feed
        return JSONResponse(await asyncio.to_thread(rivia_approval_feed.screen))
    except Exception as e:  # noqa: BLE001
        return _err(500, "internal", type(e).__name__)


async def blueprints_screen(request: Request):
    if request.method not in ("GET", "HEAD"):
        return _err(405, "method_not_allowed", "use GET")
    try:
        return JSONResponse(await asyncio.to_thread(builder.screen_view))
    except Exception as e:  # noqa: BLE001
        return _err(500, "internal", type(e).__name__)


async def blueprints_settings(request: Request):
    if request.method != "POST":
        return _err(405, "method_not_allowed", "use POST")
    try:
        raw = await request.body()
        if len(raw) > BLUEPRINTS_MAX_BODY:
            return _err(413, "too_big", "body is over %d bytes" % BLUEPRINTS_MAX_BODY)
        try:
            body = json.loads(raw or b"null")
        except ValueError:
            return _err(400, "bad_json", "body must be JSON")
        status, reply = await asyncio.to_thread(handle_blueprints_settings, body, door=DOOR)
        return JSONResponse(reply, status_code=status)
    except OSError as e:
        return _err(500, "write_failed", "the decision on this plan couldn't be saved (%s)" % type(e).__name__)
    except Exception as e:  # noqa: BLE001
        return _err(500, "internal", type(e).__name__)


def handle_presence(body, *, door=DOOR, now=None):
    """Store phone live/audio_on presence in memory for 2 minutes (door 'app_button'). Returns (status, reply)."""
    if door != DOOR:
        return 403, {"ok": False, "code": "not_allowed", "error": "only Jordan's app can set presence"}
    required = {"live", "audio_on"}
    if not isinstance(body, dict) or not required <= body.keys() or body.keys() - required - routines.PRESENCE_FLAGS:
        return 400, {
            "ok": False,
            "code": "bad_request",
            "error": "send live, audio_on and optional presence flags only",
        }

    if not all(isinstance(v, bool) for v in body.values()):
        return 400, {
            "ok": False,
            "code": "bad_value",
            "error": "presence flags must be true or false",
        }
    return 200, routines.set_presence(**body, door=door, now=now)


async def talk(request: Request):
    return await _post_turn(request, handle_talk, 16384)


def handle_talk(body, *, door=DOOR, now=None):
    import rivia_speak
    if door != DOOR:
        return 403, {"ok": False, "code": "not_allowed", "error": "app only"}
    try:
        if not isinstance(body, dict) or set(body) != {"action", "ids"}:
            raise ValueError("send action and ids")
        changed = rivia_speak.acknowledge(**body, now=now)
        return 200, {"ok": True, "updated": changed}
    except ValueError as exc:
        return 400, {"ok": False, "code": "bad_request", "error": str(exc)}


async def presence(request: Request):
    return await _post_turn(request, handle_presence, PRESENCE_MAX_BODY)


async def _post_turn(request, handler, limit):
    if request.method != "POST":
        return _err(405, "method_not_allowed", "use POST")
    try:
        raw = await request.body()
        if len(raw) > limit:
            return _err(413, "too_big", "body is over %d bytes" % limit)
        try:
            body = json.loads(raw or b"null")
        except ValueError:
            return _err(400, "bad_json", "body must be JSON")
        status, reply = await asyncio.to_thread(handler, body, door=DOOR)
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
        Route(NOTIFICATIONS_NOTE_PATH, notifications_note, methods=ALL_METHODS),
        Route(PRESENCE_PATH, presence, methods=ALL_METHODS),
        Route(TALK_PATH, talk, methods=ALL_METHODS),
        Route(CONNECTOR_RULES_SCREEN_PATH, connector_rules_screen, methods=ALL_METHODS),
        Route(CONNECTOR_RULES_SETTINGS_PATH, connector_rules_settings, methods=ALL_METHODS),
        Route("/phone/v1/screens/jobs", jobs_screen, methods=ALL_METHODS),
        Route("/phone/v1/settings/jobs", jobs_settings, methods=ALL_METHODS),
        Route(CONNECTOR_RULES_SUGGESTION_PATH, connector_rules_suggestion, methods=ALL_METHODS),
        Route(BLUEPRINTS_SCREEN_PATH, blueprints_screen, methods=ALL_METHODS),
        Route("/phone/v1/screens/approvals", approvals_screen, methods=ALL_METHODS),
        Route(BLUEPRINTS_SETTINGS_PATH, blueprints_settings, methods=ALL_METHODS),
    ]
