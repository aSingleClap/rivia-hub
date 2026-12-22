# rivia_appraisal_app.py: the phone app's door for Step 3 (emotion spec, Step 3.9, Layer 3 "Reactions"), as plain HTTP
# on the app door. DRAFT, Nov 24, not installed.
#
#   GET  /phone/v1/screens/appraisal   Layer 3's card: her would-be mood (shadow) beside her real one, the last pushes
#                              and the events behind them, how often each event came up, what was skipped and why, the
#                              latest caution flags, the shadow rewording (outcomes, pass rate, the wait it would add,
#                              the last few plain vs reworded for spot-checks), and every adjustable value by piece.
#   POST /phone/v1/settings/appraisal  {"set": {path: value}, "note": "..."} or {"reset": "all" | "piece:3.2" | path}
#   POST /phone/v1/turn/reply          {"message_id", "text", "at" (ms), "tool_only", "chat_id"?, "after_notifications"?}:
#                              the app's copy of one finished typed reply of hers, sent AFTER you've seen it. Answers
#                              at once; the shadow rewording runs in the background. Kept on the tablet (Jordan:
#                              "Keep it all"), except replies after reading notifications, which are stored as a short
#                              note only (no text, no shadow rewording).
#                              T156: optional "channel" ("text", the default, or "voice": her reply was spoken; same switches
#                              and day log, kept with channel "voice" in the day log) and "private": true (any value but
#                              false): 200 {"ok": true, "stored": false, "private": true} before anything is stored,
#                              reworded or logged.
#                              Memory M2 (Dec 3): optional "chat_id"; when Layer 9 is on, the reply also goes to the
#                              day log (rivia_memory, today.db) until the nightly dream.
#
# Same pattern as /phone/v1/screens/style: plain routes, never MCP tools, never in /rivia/v1/mcp's tools/list. Only app
# code holding the app token reaches them; every settings write checks for the "app_button" door. Rivia can't touch any
# of it.
import json
import sys
import time

from starlette.background import BackgroundTask
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

import rivia_appraisal as appraisal
import rivia_appraisal_settings as asettings
import rivia_expression as expression

SCREEN_PATH = "/phone/v1/screens/appraisal"
SETTINGS_PATH = "/phone/v1/settings/appraisal"
REPLY_PATH = "/phone/v1/turn/reply"
DOOR = "app_button"
MAX_BODY = 8192
REPLY_MAX_BODY = 16384
ALL_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]


def _err(status, code, msg):
    return JSONResponse({"ok": False, "code": code, "error": msg}, status_code=status)


def view(con=None, now=None, live=None):
    """Everything Layer 3's card shows. Reads only."""
    eff = asettings.effective()
    t = asettings.tune(eff["values"])
    a = appraisal.view(con=con, now=now, tune=t, live=live)
    x = expression.view(con=con, now=now, tune=t)
    out = {"ok": True, "layer": 3, **a, "rewording": x, **asettings.view(),
            "waits_on": ["Her replies only change once rewording is switched on, later and by hand. Until then this "
                         "is what she would have done.",
                         "Events from your messages ride on Step 7's Flash read, so they need the Gemini key on the "
                         "tablet and Step 7's word list.",
                         "Typed chat only: Live voice messages aren't copied to the tablet."]}
    try:  # the layer switches: Layer 3 or 3.6 off is said plainly; the card still shows what's stored
        import rivia_toggles as toggles
        if not toggles.runs("l3"):
            out["switched_off"] = "Layer 3 is switched off: no new events or rewording; this shows what's stored."
        elif not toggles.runs("l3.6"):
            out["switched_off"] = "3.6 rewording is switched off: replies are kept, not reworded."
    except Exception:  # noqa: BLE001
        pass
    return out


def handle_settings(body):
    if not isinstance(body, dict) or len({"set", "reset"} & set(body)) != 1:
        return 400, {"ok": False, "code": "bad_request", "error": "send exactly one of set or reset"}
    action = "set" if "set" in body else "reset"
    if set(body) - {action, "note"}:
        return 400, {"ok": False, "code": "bad_request", "error": "%s takes only an optional note beside it" % action}
    try:
        if action == "set":
            r = asettings.save(body["set"], door=DOOR, note=body.get("note"))
        else:
            r = asettings.reset(body["reset"], door=DOOR, note=body.get("note"))
    except asettings.SettingsError as e:
        return 400, {"ok": False, "code": e.code, "error": str(e)}
    return 200, {"ok": True, **asettings.view(), "edited": r["changes"]}


def handle_reply(body, con=None, now=None):
    if not isinstance(body, dict) or set(body) - {"message_id", "text", "at", "tool_only", "chat_id",
                                                  "after_notifications", "channel", "private"}:
        return 400, {"ok": False, "code": "bad_request", "error": "send message_id, text, at, tool_only, chat_id, "
                                                                  "after_notifications and channel only"}
    import rivia_turn_app
    channel = rivia_turn_app.channel_of(body)
    if channel is None:
        return 400, {"ok": False, "code": "bad_value", "error": "channel must be text or voice"}
    if channel == "voice" and (not isinstance(body.get("text"), str) or not body["text"].strip()):
        return 200, {"ok": True, "kept": False, "stored": False}   # an empty spoken reply is dropped
    if "after_notifications" in body and not isinstance(body["after_notifications"], bool):
        return 400, {"ok": False, "code": "bad_value", "error": "after_notifications must be true or false"}
    import rivia_memory as memory
    from adaptive import bridge
    original = dict(body)
    bridge.prepare(body, reply=True)
    note_only = memory.reply_is_note_only(body, now=now)
    try:
        row = expression.take_reply(body, con=con, now=now, note_only=note_only)
        if row is None:
            return 400, {"ok": False, "code": "bad_value", "error": "message_id and text are needed; tool_only is "
                                                                   "true or false"}
        # Memory M2 (Jordan, Dec 3): her finished reply also goes to the day log (today.db) when Layer 9 is on. Never
        # raises and never changes this route's answer.
        if memory.log_reply(body, now=now, note_only=note_only) and not note_only:
            try:
                import rivia_taint
                if rivia_taint.since(now) is None:
                    bridge.review(original, time.time() if now is None else now)
            except Exception:  # noqa: BLE001
                pass  # A skipped delivery review must never duplicate a completed reply.
        if not note_only:
            rivia_turn_app.tag_channel("reply", body.get("message_id"), channel)
    finally:
        if note_only:
            body.clear()
    if note_only:
        return 200, {"ok": True, "kept": True, "note_only": True, "outcome": row["outcome"]}
    return 200, {"ok": True, "kept": True, "outcome": row["outcome"]}


def reword_after(body, status, outcome=None, now=None):
    if status != 200 or not isinstance(body, dict):
        return None
    if outcome is None and body.get("channel") == "voice" and not str(body.get("text") or "").strip():
        return None
    import rivia_memory as memory
    if memory.reply_is_note_only(body, now=now):
        body.clear()
        return None
    if outcome is not None and outcome != "waiting":
        return None
    mid = body.get("message_id")
    if not mid:
        return None

    def run():
        try:
            expression.reword(mid)
        except Exception as e:  # noqa: BLE001
            print("rivia: Step 3 rewording skipped a reply (%s)" % type(e).__name__, file=sys.stderr)
        finally:
            body.clear()
    return run


async def _body(request, limit=MAX_BODY):
    raw = await request.body()
    if len(raw) > limit:
        return None, _err(413, "too_big", "body is over %d bytes" % limit)
    try:
        return json.loads(raw or b"null"), None
    except ValueError:
        return None, _err(400, "bad_json", "body must be JSON")


async def screen(request: Request):
    if request.method not in ("GET", "HEAD"):
        return _err(405, "method_not_allowed", "use GET")
    try:
        return JSONResponse(view(now=time.time()))
    except Exception as e:  # noqa: BLE001  (a broken file must not take the server down)
        return _err(500, "internal", type(e).__name__)


async def settings(request: Request):
    if request.method != "POST":
        return _err(405, "method_not_allowed", "use POST")
    try:
        if getattr(request.state, "is_private", False):
            from rivia_turn_app import PRIVATE_ANSWER
            return JSONResponse(PRIVATE_ANSWER)
        body, bad = await _body(request)
        if bad is not None:
            return bad
        status, reply = handle_settings(body)
        return JSONResponse(reply, status_code=status)
    except Exception as e:  # noqa: BLE001  (a broken file must not take the server down)
        return _err(500, "internal", type(e).__name__)


async def reply_copy(request: Request):
    if request.method != "POST":
        return _err(405, "method_not_allowed", "use POST")
    body = None
    later = None
    try:
        if getattr(request.state, "is_private", False):
            from rivia_turn_app import PRIVATE_ANSWER
            return JSONResponse(PRIVATE_ANSWER)
        body, bad = await _body(request, REPLY_MAX_BODY)
        if bad is not None:
            return bad
        status, reply = handle_reply(body)
        later = reword_after(body, status, reply.get("outcome") if isinstance(reply, dict) else None)
        return JSONResponse(reply, status_code=status, background=BackgroundTask(later) if later else None)
    except Exception as e:  # noqa: BLE001
        return _err(500, "internal", type(e).__name__)
    finally:
        if later is None and isinstance(body, dict):
            body.clear()


def routes():
    """What rivia_server hands build_app beside /phone/v1/screens/style. Every method lands here (405 for the rest) so
    none falls through to the MCP mounts."""
    return [Route(SCREEN_PATH, screen, methods=ALL_METHODS),
            Route(SETTINGS_PATH, settings, methods=ALL_METHODS),
            Route(REPLY_PATH, reply_copy, methods=ALL_METHODS)]
