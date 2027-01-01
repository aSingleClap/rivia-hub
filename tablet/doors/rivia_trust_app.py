# rivia_trust_app.py: the phone app's door for Step 6 (emotion spec, Step 6.9), as plain HTTP on the app door.
# DRAFT, Nov 23, not installed.
#
#   GET  /phone/v1/screens/trust            Layer 6's card: her two scores, sure-by-area and flags, the off switch, the
#                              hard limits (read-only), the action log, the skill tree, and every adjustable value
#                              grouped by piece (6.3 to 6.5). Dec 7 (refactor piece 3b): the old trust number and
#                              unlocks are retired. Dec 7 (piece 3f, app v88 on the phone): the v86 shims are gone too,
#                              so the answer no longer carries "trust", "unlocks" or "days".
#   POST /phone/v1/settings/trust           {"set": {path: value}, "note": "..."} or {"reset": "all" | "piece:6.4" | path}
#   POST /phone/v1/settings/trust/feedback  a thumbs up or down on one of her messages:
#                              {"value": 1 | -1, "message_id": "...", "text": "<her message>", "day": "YYYY-MM-DD"?}
#                              The text is only used to pick the area (6.3) and is kept so you can see what you rated.
#   POST /phone/v1/turn/words               a copy of a message you typed in a Rivia chat (your chats go phone -> Google
#                              and never pass the tablet, so the app sends this copy):
#                              {"message_id": "...", "text": "<your message>", "reply_text": "<her reply before it>"?}
#                              Tablet code (rivia_satisfaction.read_words), not Rivia, decides praise, correction or
#                              neither. Your text is read and dropped; only what was heard is kept. Her reply's words
#                              only pick the area for a correction.
#                              Step 7 (DRAFT, Nov 24): also optional "sent_at" and "reply_at" (when you sent it and
#                              when her reply before it arrived, milliseconds since 1970). After Step 6's reading, the
#                              same copy goes to rivia_reading (numbers only, text dropped) and the Flash read runs
#                              in the background. A Step 7 problem never changes this route's answer.
#                              Memory M1 (Dec 3): when Layer 9 is on, his text and her reply_text are also kept in
#                              today.db (rivia_memory) for one day, until the nightly dream. Optional "chat_id".
#                              T050 (Dec 12): optional "reply_after_notifications" (true or false). true means her reply
#                              before it came after she read your notifications: today.db keeps only a short note
#                              in place of reply_text, never her words.
#                              T156: optional "channel" ("text", the default, or "voice": a copy of words he spoke; same
#                              switches, day log and Step 7 reading as typed words, kept with channel "voice" in the
#                              day log, except that Step 8's ALL-CAPS and rapid-fire signals don't apply to speech; an
#                              empty or partial ("partial": true) transcript is dropped: 200, stored false).
#                              Optional "private": true (any value but false) means a private chat: 200
#                              {"ok": true, "stored": false, "private": true} before anything is read, stored, sent
#                              to a model or logged. The same flag on the thumb route stores nothing.
#   POST /phone/v1/settings/trust/skill     {"skill": "tool:<name>", "mode": 1 | 2 | 3, "note": "..."}  skill tree
#   POST /phone/v1/settings/trust/kill      {"kill": true | false, "note": "..."}  the off switch
#
# Same pattern as /phone/v1/screens/progress (Step 5.7) and the emotion button (Step 1.5): plain routes, never MCP
# tools, so they are never in /rivia/v1/mcp's tools/list (what the app hands Gemini). Only app code holding the app
# token reaches them; rivia_auth's bearer gate covers everything under /phone/. Rivia can't rate herself, step up a
# skill or touch the off switch: no tool reaches these, and every write checks for the "app_button" door.
#
# Rules: never register these with mcp.tool(), never add them to rivia_tools.ACTIONS, import no tool module.
# test_trust_app.py checks all three.
import json
import time
from zoneinfo import ZoneInfo
from datetime import datetime

from starlette.background import BackgroundTask
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

import rivia_satisfaction as sat
import rivia_trust as trust
import rivia_trust_settings as tsettings

TZ = ZoneInfo("America/New_York")   # Jordan's day

SCREEN_PATH = "/phone/v1/screens/trust"
SETTINGS_PATH = "/phone/v1/settings/trust"
FEEDBACK_PATH = "/phone/v1/settings/trust/feedback"
SKILL_PATH = "/phone/v1/settings/trust/skill"   # skill tree (Dec 4): Jordan steps a tool skill up or down, by hand
KILL_PATH = "/phone/v1/settings/trust/kill"
WORDS_PATH = "/phone/v1/turn/words"
DOOR = "app_button"
WORDS_DOOR = "app_words"
REPLY_MAX = 2000
MAX_BODY = 8192
ALL_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]



def _err(status, code, msg):
    return JSONResponse({"ok": False, "code": code, "error": msg}, status_code=status)


def _open(con):
    if con is not None:
        return con, False
    import rivia_normal as normal
    return normal.db_open(), True


def _today(now):
    return datetime.fromtimestamp(now, TZ).date().isoformat()


def view(con=None, now=None):
    """Everything Layer 6's card shows. Reads only."""
    import rivia_trust_shadow as ts
    now = time.time() if now is None else now
    con, own = _open(con)
    try:
        state = ts.last_state(con)
        if state is not None:
            state = {k: v for k, v in state.items() if k not in ("ladder", "trust")}   # older rows on disk may still carry these
        acts = trust.actions(con, 30)
        sigs = sat.rows(con, now - 30 * 86400)
        try:
            import rivia_skills as skills
            skill_view = skills.view(con, now)
        except Exception as e:  # noqa: BLE001
            skill_view = {"state": None, "log": [], "note": "the skill tree couldn't be read (%s)" % type(e).__name__}
    finally:
        if own:
            con.close()
    sv = tsettings.view()
    return {
        "ok": True, "layer": tsettings.LAYER, "shadow": True,
        "state": state,
        "note": None if state else "nothing yet: your thumbs, words and corrections count as they come in",
        "kill": trust.kill_state(),
        "hard_limits": trust.HARD_LIMITS,
        # The adjustable values, in /phone/v1/screens/progress's shape (layers, notes, locked, history, changed, problems).
        **sv,
        "problems": sv["problems"],
        "actions": acts,
        "thumbs": [s for s in sigs if s["source"] == "thumb"][-20:],
        "skills": skill_view,
    }


def handle_settings(body):
    if not isinstance(body, dict) or len({"set", "reset"} & set(body)) != 1:
        return 400, {"ok": False, "code": "bad_request", "error": "send exactly one of set or reset"}
    action = "set" if "set" in body else "reset"
    if set(body) - {action, "note"}:
        return 400, {"ok": False, "code": "bad_request", "error": "%s takes only an optional note beside it" % action}
    try:
        if action == "set":
            r = tsettings.save(body["set"], door=DOOR, note=body.get("note"))
        else:
            r = tsettings.reset(body["reset"], door=DOOR, note=body.get("note"))
    except tsettings.SettingsError as e:
        return 400, {"ok": False, "code": e.code, "error": str(e)}
    return 200, {"ok": True, **tsettings.view(), "edited": r["changes"]}


def handle_feedback(body, con=None, now=None):
    now = time.time() if now is None else now
    if not isinstance(body, dict) or set(body) - {"value", "message_id", "text", "day", "note"}:
        return 400, {"ok": False, "code": "bad_request",
                     "error": "send value (1 or -1), message_id, text, and optionally day and note"}
    if not isinstance(body.get("message_id"), str) or not body["message_id"]:
        return 400, {"ok": False, "code": "bad_request", "error": "message_id is needed, so one message counts once"}
    con, own = _open(con)
    try:
        # One thumb per message: a new press replaces the old one (you changed your mind), it never adds a second.
        # Saved first and checked, then any older press on the same message is taken off, so a refused press
        # never loses the one before it.
        row = sat.add(con, "thumb", body.get("value"), door=DOOR, day=body.get("day") or _today(now), now=now,
                      message_id=body["message_id"], text=body.get("text"), note=body.get("note"))
        con.execute("delete from trust_feedback where source = 'thumb' and message_id = ? and id != ?",
                    (body["message_id"], row["id"]))
    except sat.FeedbackError as e:
        return 400, {"ok": False, "code": e.code, "error": str(e)}
    finally:
        if own:
            con.close()
    return 200, {"ok": True, "saved": row}


def is_late_copy(body, now=None):
    """True when a words copy carries a trusted sent_at older than Layer 3's late_copy_min minutes.
    Missing or untrusted sent_at means on time."""
    if not isinstance(body, dict):
        return False
    now = time.time() if now is None else now
    import rivia_reading as reading
    sent = reading.trust_ms(body.get("sent_at"), now)
    if sent is None:
        return False
    try:
        import rivia_appraisal_settings as asettings
        limit_min = asettings.effective()["values"]["events.late_copy_min"]
    except Exception:  # noqa: BLE001
        limit_min = 30
    return (now - sent) > float(limit_min) * 60.0


def handle_words(body, con=None, now=None):
    now = time.time() if now is None else now
    if not isinstance(body, dict) or set(body) - {"message_id", "text", "reply_text", "day", "sent_at", "reply_at",
                                                  "chat_id", "reply_after_notifications", "channel", "partial",
                                                  "private"}:
        return 400, {"ok": False, "code": "bad_request",
                     "error": "send message_id and text, and optionally reply_text, day, sent_at, reply_at, chat_id, "
                              "reply_after_notifications, channel and partial"}
    import rivia_turn_app
    channel = rivia_turn_app.channel_of(body)
    if channel is None:
        return 400, {"ok": False, "code": "bad_value", "error": "channel must be text or voice"}
    if "partial" in body and not isinstance(body["partial"], bool):
        return 400, {"ok": False, "code": "bad_value", "error": "partial must be true or false"}
    if channel == "voice" and (body.get("partial") is True or not isinstance(body.get("text"), str)
                               or not body["text"].strip()):
        # A transcript that is empty or still being spoken is not a message: nothing is read or kept.
        return 200, {"ok": True, "counted": False, "stored": False, "heard": None, "saved": None}
    if "reply_after_notifications" in body and not isinstance(body["reply_after_notifications"], bool):
        return 400, {"ok": False, "code": "bad_value", "error": "reply_after_notifications must be true or false"}
    mid, text, reply = body.get("message_id"), body.get("text"), body.get("reply_text")
    if not isinstance(mid, str) or not mid or len(mid) > 80:
        return 400, {"ok": False, "code": "bad_request", "error": "message_id is needed, so one message counts once"}
    if not isinstance(text, str) or len(text) > sat.WORDS_MAX:
        return 400, {"ok": False, "code": "bad_value", "error": "text must be up to %d characters" % sat.WORDS_MAX}
    if reply is not None and (not isinstance(reply, str) or len(reply) > REPLY_MAX):
        return 400, {"ok": False, "code": "bad_value", "error": "reply_text must be up to %d characters" % REPLY_MAX}
    from adaptive import bridge
    bridge.prepare(body)
    text, reply = body["text"], body.get("reply_text")
    import rivia_toggles as toggles
    if not toggles.runs("l6.words"):
        # 6.3's praise/correction check is switched off: still a valid copy, answered 200, so Step 7 can read it.
        return 200, {"ok": True, "counted": False, "heard": None, "saved": None,
                     "note": "Your words copy (6.3) is switched off; nothing was counted"}
    # Memory M1 (Jordan, Dec 3: "Yes"): the day log keeps his message and her reply before it in today.db for one
    # day, when Layer 9 is on. Never raises and never changes this route's answer.
    import rivia_memory as memory
    memory.log_words(body, now=now)
    rivia_turn_app.tag_channel("message", mid, channel)
    late = is_late_copy(body, now=now)
    import rivia_action_gate   # the second check may see this text only with its chat, message id and late flag; memory only
    rivia_action_gate.record_message(text, chat_id=body.get("chat_id"), message_id=mid, late=late, now=now)
    value, heard = sat.read_words(text, sat.right_after_reply(reply, body.get("sent_at"), body.get("reply_at")))
    con, own = _open(con)
    try:
        sat.prepare(con)
        existing = con.execute("select id, at, day, source, value, area, note from trust_feedback "
                               "where source = 'words' and message_id = ? order by id desc limit 1",
                               (mid,)).fetchone()
        row = None
        if value is not None:
            area = sat.area_from_text(reply or text) if value < 0 else "chat"
            note = ("heard: %s" % heard)[:sat.NOTE_MAX]
            if existing and existing[4] == float(value) and existing[5] == area and existing[6] == note:
                # Resend of the same message with the same Step 6 verdict: keep the existing row and id.
                row = {"id": existing[0], "at": existing[1], "day": existing[2], "source": existing[3],
                       "value": existing[4], "area": existing[5]}
            else:
                row = sat.add(con, "words", value, door=WORDS_DOOR, day=body.get("day") or _today(now), now=now,
                              area=area, message_id=mid, note=note, late=late)
        # One per message. An edited message is sent again with the same id: its new reading replaces the old one,
        # and an edit that took the praise or correction out takes the old signal off.
        con.execute("delete from trust_feedback where source = 'words' and message_id = ? and id != ?",
                    (mid, row["id"] if row else -1))
    except sat.FeedbackError as e:
        return 400, {"ok": False, "code": e.code, "error": str(e)}
    finally:
        if own:
            con.close()
    return 200, {"ok": True, "counted": row is not None, "heard": heard, "saved": row}


def reading_after(body, status, now=None):
    """Step 7: once Step 6 has answered the phone, read the same copy for Step 7 (it may read the calendar), then the
    Flash read, all in the background so the phone never waits. Errors stay there: Step 6's answer is already sent."""
    from rivia_checkin_proof import is_private

    if not isinstance(body, dict) or is_private(body):
        return None
    if body.get("channel") == "voice" and (body.get("partial") is True or not isinstance(body.get("text"), str)
                                           or not body["text"].strip()):
        _line_done(body)   # a dropped voice transcript is never read
        return None
    if status != 200:
        _line_done(body)   # nothing will read it, so a mood line waiting on it needn't wait (Nov 28)
        return None
    if is_late_copy(body, now=now):
        _line_done(body)   # late copy: no Flash read or Step 3; release any waiting mood line
        return None
    import rivia_toggles as toggles
    if not toggles.runs("l7"):
        _line_done(body)
        return None   # Layer 7 is switched off: the copy is dropped unread (Layer 8 needs it, so it stops too)
    return lambda: reading_run(body)


def _line_done(body):
    """Nov 28 (Jordan: "Lets make this change"): tells a mood line waiting on this message (GET
    /phone/v1/turn/context?after=) that its read is over, so it goes out with Step 3's push in it. Never raises."""
    try:
        import rivia_line_wait as line_wait
        line_wait.mark_done(body.get("message_id"))
    except Exception:  # noqa: BLE001
        pass


def reading_run(body):
    release = True
    try:
        try:
            import rivia_reading as reading
            import rivia_reading_flash as flash
            prev = reading.resend_status(body)
            if prev is not None:
                if prev == "waiting":
                    release = False   # first read is still under way and will release the line when done
                return
            row = reading.take(body)
            if row is not None and row["flash_status"] == "waiting":
                flash.read(row["message_id"], body["text"])
        except Exception as e:  # noqa: BLE001
            import sys
            print("rivia: Step 7 reading skipped a message (%s)" % type(e).__name__, file=sys.stderr)
        # Dec 4 (Layer 8 live through the line, 8.10): Step 8 now runs BEFORE the line is released, so the style for
        # this very message goes out with her mood line. It's local work (no network), a few milliseconds.
        try:
            import rivia_toggles as toggles
            if toggles.runs("l8"):
                import rivia_style as style   # Step 8: her style, after Step 7 has read the message
                # Speech has no ALL-CAPS and no rapid-fire typing: those two signals are switched off for voice.
                tune = None
                if body.get("channel") == "voice":
                    tune = dict(style._tune(), caps_words=10 ** 9, rapid_count=10 ** 9)
                style.take(body.get("message_id"), body.get("text"), tune=tune)
        except Exception as e:  # noqa: BLE001  (Step 8 failing never stops Steps 6 and 7)
            import sys
            print("rivia: Step 8 style skipped a message (%s)" % type(e).__name__, file=sys.stderr)
    finally:
        if release:
            _line_done(body)   # after the Flash read, Step 3's push and Step 8's style
        body.clear()   # your text is dropped once read


def handle_skill(body, con=None, now=None):
    """Skill tree: {"skill": "tool:<name>", "mode": 1 | 2 | 3, "note": "..."} from Jordan's app button."""
    if not isinstance(body, dict) or set(body) - {"skill", "mode", "note"} or "skill" not in body or "mode" not in body:
        return 400, {"ok": False, "code": "bad_request", "error": "send skill, mode, and optionally note"}
    import rivia_skills as skills
    con, own = _open(con)
    try:
        m = skills.set_mode(con, body["skill"], body["mode"], door=DOOR, note=body.get("note"), now=now)
    except skills.SkillError as e:
        return (403 if e.code in ("hard_limit", "not_earned") else 400), {"ok": False, "code": e.code,
                                                                          "error": str(e)}
    finally:
        if own:
            con.close()
    return 200, {"ok": True, "skill": body["skill"], "mode": m}


def handle_kill(body, con=None, now=None):
    if not isinstance(body, dict) or set(body) - {"kill", "note"} or "kill" not in body:
        return 400, {"ok": False, "code": "bad_request", "error": "send kill (true or false), and optionally note"}
    con, own = _open(con)
    try:
        k = trust.set_kill(body["kill"], door=DOOR, note=body.get("note"), now=now, con=con)
    except trust.TrustError as e:
        return 400, {"ok": False, "code": e.code, "error": str(e)}
    finally:
        if own:
            con.close()
    return 200, {"ok": True, "kill": k}


async def _body(request):
    raw = await request.body()
    if len(raw) > MAX_BODY:
        return None, _err(413, "too_big", "body is over %d bytes" % MAX_BODY)
    try:
        return json.loads(raw or b"null"), None
    except ValueError:
        return None, _err(400, "bad_json", "body must be JSON")


def _post_only(fn, after=None):
    async def endpoint(request: Request):
        if request.method != "POST":
            return _err(405, "method_not_allowed", "use POST")
        try:
            from rivia_turn_app import PRIVATE_ANSWER, request_private
            if request_private(request):
                return JSONResponse(PRIVATE_ANSWER)
            body, bad = await _body(request)
            if bad is not None:
                return bad
            status, reply = fn(body)
            later = after(body, status) if after else None
            headers = {}
            if fn is handle_words and status == 200 and isinstance(body, dict):
                from adaptive import bridge
                import rivia_perf
                if body.get("text") == bridge.COMMAND:
                    headers["X-Rivia-Memory-Command"] = "1"
                if rivia_perf.enabled():
                    try:
                        import rivia_line_wait
                        rivia_line_wait.mark_words(body, interpret=later is not None)
                    except Exception:
                        pass  # A cue must never prevent the accepted copy or its background read.
            return JSONResponse(reply, status_code=status, headers=headers,
                                background=BackgroundTask(later) if later else None)
        except Exception as e:  # noqa: BLE001  (a broken file must not take the server down)
            return _err(500, "internal", type(e).__name__)
    return endpoint


async def screen(request: Request):
    if request.method not in ("GET", "HEAD"):
        return _err(405, "method_not_allowed", "use GET")
    try:
        return JSONResponse(view())
    except Exception as e:  # noqa: BLE001
        return _err(500, "internal", type(e).__name__)


settings = _post_only(handle_settings)
feedback = _post_only(handle_feedback)
words = _post_only(handle_words, after=reading_after)
skill = _post_only(handle_skill)
kill = _post_only(handle_kill)


def routes():
    """What rivia_server hands build_app beside the emotion button and /phone/v1/screens/progress. Every method lands
    here (405 for the rest) so none falls through to the MCP mounts."""
    return [Route(SCREEN_PATH, screen, methods=ALL_METHODS),
            Route(SETTINGS_PATH, settings, methods=ALL_METHODS),
            Route(FEEDBACK_PATH, feedback, methods=ALL_METHODS),
            Route(WORDS_PATH, words, methods=ALL_METHODS),
            Route(SKILL_PATH, skill, methods=ALL_METHODS),
            Route(KILL_PATH, kill, methods=ALL_METHODS)]
