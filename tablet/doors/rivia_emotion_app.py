# rivia_emotion_app.py: the phone app's manual-control button for Rivia's emotion state (emotion
# spec, Step 1.5), as plain HTTP on the app door:
#
#   GET  /phone/v1/screens/emotion    the state plus its current label (reads only)
#   POST /phone/v1/settings/emotion   {"set": {"v", "a", "d"}} or {"nudge": {"dv", "da", "dd"}}, optional "note"
#   line_reply() / line_after()       the injection line half of GET /phone/v1/turn/context (rivia_turn_app) for
#                                     Gemini's prompt: {"ok": true, "line": "mood: annoyance, intensity 2 of 4",
#                                     "shadow": false}. A calm line at neutral, "" when Layer 1 is off or on failure.
#                                     Each call logs one inject_log row; with after=<message_id>, waits for the Flash
#                                     read of that typed message, at most rivia_line_wait.WAIT_S.
#
# 2.4, what the dial moves: emotion freely; mood and baseline only while the lock is open (10 minutes
# from an unlock press), and every mood or baseline change carries a tag, logged in change_log.tag and
# in the cause: "test" (end_test puts the layer back) or, for baseline only, "calibration" (a lasting
# change). GET still returns emotion as "state" (what app v55.0 reads) and adds "layers" (all three,
# each with its label and the hand change standing on it), "dial" and "lock".
#
# 2.3 (Jordan, Nov 21): her normal counts as neutral. Emotion and mood are labelled against her baseline
# (label(rest=)), so within NEUTRAL_BELOW of it they read neutral. 2.9 merge: the baseline row itself is
# labelled as its own point (against her baseline it would always read neutral), so the app can show what
# her normal is; a baseline change's old/new are labelled the same way.
#
# Why a plain route and not an MCP tool: every tool on /rivia/v1/mcp is in that door's tools/list, which is
# what the app hands Gemini (minus whatever the app's own filter hides). A route is never in tools/list,
# so Gemini can't see it or call it, whatever the app's filter does. Only app code that knows the path
# and holds the app token can reach it. The bearer gate (rivia_auth) already covers it: both routes sit
# under /phone/, so they need the app token; the admin token gets 403 and no token gets 401.
#
# Rules: never register these functions with mcp.tool(), never add them to the tool table
# (rivia_tools.ACTIONS), and keep this the only module that writes with door "app_button".
# test_emotion_app.py checks all three, and on the tablet checks the live /rivia/v1/mcp tools/list too.
import json
import time
from contextlib import closing
from datetime import datetime, time as wall_time

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

import rivia_emotion as emo

SCREEN_PATH = "/phone/v1/screens/emotion"
SETTINGS_PATH = "/phone/v1/settings/emotion"
ALL_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
DOOR = "app_button"
CAUSE = "manual"
MAX_BODY = 2048  # a set or nudge is under 200 bytes
NOTE_MAX = 200
# 2.4: the layers the dial may move. Emotion first, so a press with no "layer" field means emotion.
# Jordan (Nov 21): mood and baseline as buttons for testing, behind a lock, every change marked manual and
# tagged test or permanent. Taking a name out of HAND_LAYERS makes that layer read-only again.
HAND_LAYERS = ("emotion", "mood", "baseline")
LOCKED = ("mood", "baseline")               # move only while the lock is open
TAGS_BY_LAYER = {"mood": ("test",), "baseline": ("test", "calibration")}  # emotion takes no tag
UNLOCK_SECONDS = 600                        # the lock closes itself 10 minutes after it was opened
_lock = {"until": 0.0}                      # time.monotonic(); in memory, so a server restart locks it


def _hand_layers():
    """HAND_LAYERS checked: known layers only, emotion first, every locked layer has tags. A bad edit fails
    loudly (500 over HTTP), never widens the dial."""
    hand = tuple(HAND_LAYERS)
    if (not hand or hand[0] != emo.LAYER or len(set(hand)) != len(hand) or set(hand) - set(emo.LAYERS)
            or set(LOCKED) - set(emo.LAYERS) or emo.LAYER in LOCKED
            or any(not TAGS_BY_LAYER.get(n) or set(TAGS_BY_LAYER[n]) - {"test", "calibration"} for n in LOCKED)):
        raise RuntimeError("HAND_LAYERS must start with %r and name only %s; locked layers need tags"
                           % (emo.LAYER, ", ".join(emo.LAYERS)))
    return hand


def _seconds_left():
    return max(0, int(round(_lock["until"] - time.monotonic())))


def lock_view():
    left = _seconds_left()
    return {"locked": left == 0, "seconds_left": left, "layers": list(LOCKED)}


def _rest():
    """Her baseline as (v, a, d), for label(rest=) (2.3: her normal reads neutral)."""
    b = emo.read(layer="baseline")
    return b["v"], b["a"], b["d"]


def _view(state, rest=None):
    """A state row plus the word and intensity label() gives it, measured against her baseline (rest)."""
    lab = emo.label(state["v"], state["a"], state["d"], rest=rest)
    return {"v": state["v"], "a": state["a"], "d": state["d"], "updated": state["updated"],
            "label": lab["name"], "intensity": lab["intensity"], "magnitude": round(lab["magnitude"], 3)}


def get_reply():
    """What GET returns. "state" is emotion, as in Step 1 (app v55.0 reads it). "layers" has all three rows,
    read together, each with its label and "manual": the hand change standing on it (None, an open test or
    the latest calibration). "dial" says what moves, what needs the lock and which tags each layer takes;
    "lock" says whether it is open and for how long."""
    hand = _hand_layers()
    con = emo.db_open()
    try:
        rows = emo.read_all(con)
        b = rows["baseline"]
        rest = (b["v"], b["a"], b["d"])
        layers = {}
        for name in emo.LAYERS:
            layers[name] = _view(rows[name], None if name == "baseline" else rest)
            layers[name]["manual"] = emo.manual_marker(name, DOOR, con) if name in LOCKED else None
    finally:
        con.close()
    return {"ok": True, "state": _view(rows[emo.LAYER], rest), "layers": layers,
            "dial": {"moves": list(hand), "locked": [n for n in hand if n in LOCKED],
                     "read_only": [n for n in emo.LAYERS if n not in hand],
                     "tags": {n: list(TAGS_BY_LAYER[n]) for n in hand if n in LOCKED}},
            "lock": lock_view()}


def _err(status, code, msg):
    return JSONResponse({"ok": False, "code": code, "error": msg}, status_code=status)


def _note(body):
    note = body.get("note")
    if note is None:
        return None
    if not isinstance(note, str):
        raise emo.EmotionError("bad_value", "note must be text")
    note = note.strip()
    if len(note) > NOTE_MAX:
        raise emo.EmotionError("bad_value", "note is longer than %d characters" % NOTE_MAX)
    return note or None


def _nums(part, keys, name):
    if not isinstance(part, dict) or set(part) - set(keys):
        raise emo.EmotionError("bad_value", "%s takes only %s" % (name, ", ".join(keys)))
    return [part.get(k, 0) for k in keys]


def _bad(code, msg):
    return 400, {"ok": False, "code": code, "error": msg}


def _moved(r, layer, tag):
    rest = None if layer == "baseline" else _rest()
    return 200, {"ok": True, "old": _view(r["old"], rest), "new": _view(r["new"], rest), "clamped": r["clamped"],
                 "layer": layer, "tag": tag}


ACTIONS = ("set", "nudge", "end_test", "unlock", "lock")


def handle(body):
    """One button press, already parsed. Returns (status, reply dict). Kept apart from Starlette so the
    test can call it directly too.
      {"set": {v, a, d}} / {"nudge": {dv, da, dd}}, optional "layer" (emotion), "tag", "note"
      {"unlock": true} opens the lock for UNLOCK_SECONDS; {"lock": true} closes it
      {"end_test": "mood" | "baseline"}, optional "note": back to where the layer was before its open test
        (allowed while locked: it only undoes a test)"""
    hand = _hand_layers()
    if isinstance(body, dict) and len(hand) == 1 and ({"layer", "tag", "end_test", "unlock", "lock"} & set(body)):
        # every hand layer switched off: the dial is emotion only, refused exactly as in 2.1
        return _bad("bad_request", "the dial moves emotion only; mood and baseline are read-only")
    if not isinstance(body, dict) or len(set(ACTIONS) & set(body)) != 1:
        return _bad("bad_request", "send exactly one of set, nudge, end_test, unlock or lock")
    action = (set(ACTIONS) & set(body)).pop()

    # The layer switches (rivia_toggles, Nov 24): Layer 1 off refuses every write; Layer 2 off refuses mood and
    # baseline writes. Reads (GET) still answer. Unlock and lock only open or close the lock, so they aren't writes.
    if action in ("set", "nudge", "end_test"):
        import rivia_toggles as toggles
        target = body.get("end_test") if action == "end_test" else body.get("layer", emo.LAYER)
        if not toggles.runs("l1"):
            return 409, {"ok": False, "code": "layer_off", "error": "Layer 1 is off"}
        if target in LOCKED and not toggles.runs("l2"):
            return 409, {"ok": False, "code": "layer_off", "error": "Layer 2 is off"}

    if action in ("unlock", "lock"):
        if set(body) != {action} or body[action] is not True:
            return _bad("bad_request", "send {\"%s\": true} on its own" % action)
        _lock["until"] = time.monotonic() + UNLOCK_SECONDS if action == "unlock" else 0.0
        return 200, {"ok": True, "lock": lock_view()}

    if action == "end_test":
        layer = body["end_test"]
        if set(body) - {"end_test", "note"}:
            return _bad("bad_request", "end_test takes only a layer and an optional note")
        if not isinstance(layer, str) or layer not in hand or layer not in LOCKED:
            return _bad("bad_layer", "end_test takes %s" % " or ".join(n for n in hand if n in LOCKED))
        try:
            r = emo.end_test(layer, door=DOOR, note=_note(body))
        except emo.EmotionError as e:
            return _bad(e.code, str(e))
        return _moved(r, layer, "test_end")

    if set(body) - {action, "note", "layer", "tag"}:
        return _bad("bad_request", "%s takes only layer, tag and note beside it" % action)
    layer = body.get("layer", emo.LAYER)
    if not isinstance(layer, str) or layer not in emo.LAYERS:
        return _bad("bad_layer", "layer must be one of %s" % ", ".join(hand))
    if layer not in hand:
        return _bad("read_only", "the dial can't move %s" % layer)
    tag = body.get("tag")
    if layer in LOCKED:
        if _seconds_left() == 0:
            return _bad("locked", "%s is locked; unlock it first" % layer)
        if tag is None:
            return _bad("tag_needed", "a %s change needs a tag: %s" % (layer, " or ".join(TAGS_BY_LAYER[layer])))
        if tag not in TAGS_BY_LAYER[layer]:
            return _bad("bad_tag", "%s takes the tag %s" % (layer, " or ".join(TAGS_BY_LAYER[layer])))
    elif tag is not None:
        return _bad("bad_tag", "%s takes no tag" % layer)
    cause = CAUSE if tag is None else "%s %s" % (CAUSE, tag)
    try:
        note = _note(body)
        if action == "set":
            v, a, d = _nums(body["set"], ("v", "a", "d"), "set")
            if not set(body["set"]) >= {"v", "a", "d"}:
                raise emo.EmotionError("bad_value", "set needs v, a and d")
            r = emo.write(v, a, d, cause=cause, note=note, door=DOOR, layer=layer, tag=tag)
        else:
            dv, da, dd = _nums(body["nudge"], ("dv", "da", "dd"), "nudge")
            r = emo.nudge(dv, da, dd, cause=cause, note=note, door=DOOR, layer=layer, tag=tag)
    except emo.EmotionError as e:
        return _bad(e.code, str(e))
    return _moved(r, layer, tag)


def _layers_off():
    """A plain line when Layer 1 or 2 is switched off, else None (then the reply is exactly as before)."""
    try:
        import rivia_toggles as toggles
        if not toggles.runs("l1"):
            return "Layer 1 is off: the dial is paused (reads still answer)."
        if not toggles.runs("l2"):
            return "Layer 2 is off: mood and baseline changes are paused (reads still answer)."
    except Exception:  # noqa: BLE001
        pass
    return None


async def screen(request: Request):
    if request.method not in ("GET", "HEAD"):
        return _err(405, "method_not_allowed", "use GET")
    try:
        reply = get_reply()
        off = _layers_off()
        if off:
            reply["note"] = off
        return JSONResponse(reply)
    except Exception as e:  # noqa: BLE001  (a broken emotion.db must not take the server down)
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
        status, reply = handle(body)
        return JSONResponse(reply, status_code=status)
    except Exception as e:  # noqa: BLE001  (a broken emotion.db must not take the server down)
        return _err(500, "internal", type(e).__name__)


def _turn_mood_line():
    """Return the line and its snapshot, and log the exact line returned to the phone."""
    import rivia_inject as inject

    try:
        state, built = inject._build()
        line = ""
        if not inject.SHADOW and inject.layer_on():
            line = "Your mood right now: calm, nothing pulling at you." if built["name"] == "neutral" else built["line"]
        inject._log(built, state, inject.SHADOW, line)
        return line, built
    except Exception:  # noqa: BLE001
        return "", None


def _delivery_style_row(now, con=None):
    import rivia_normal as normal
    import rivia_style as style

    from contextlib import nullcontext
    with (closing(normal.db_open()) if con is None else nullcontext(con)) as con:
        # The table can be absent before Layer 8 has logged its first line.
        if not con.execute("select 1 from sqlite_master where type = 'table' and name = 'style_log'").fetchone():
            return None
        row = con.execute("select at, row from style_log where kind = 'line' order by id desc limit 1").fetchone()
    if not row or now - row[0] > style.LINE_FRESH_S:
        return None
    return json.loads(row[1])


def _delivery_quiet_now(now):
    import rivia_speak as speak
    import rivia_time as rtime

    local = datetime.fromtimestamp(now, rtime.TZ).time()
    settings = speak.get_settings()
    start = wall_time.fromisoformat(settings["quiet_start"])
    end = wall_time.fromisoformat(settings["quiet_end"])
    return start <= local < end if start <= end else local >= start or local < end


def line_reply():
    """The mood/style/delivery/caution/permissions half of GET /phone/v1/turn/context."""
    import rivia_perf
    if rivia_perf.fast():
        import rivia_normal
        try:
            db = rivia_normal.db_open()
        except Exception:
            db = None
        if db is not None:
            # One autocommit connection in this request's thread, no shared
            # transaction or shared data between requests.
            with closing(db):
                return _line_reply(db)
    return _line_reply(None)


def _line_reply(con):
    import rivia_inject as inject
    line, snapshot = _turn_mood_line()
    out = {"ok": True, "line": line, "shadow": bool(inject.SHADOW)}
    # Layer 8 live (8.10, Dec 4): how she should sound for this reply, beside the mood. "" when off or nothing to add.
    try:
        import rivia_style as style
        out["style"] = style.for_line(con) if con is not None else style.for_line()
    except Exception:  # noqa: BLE001
        out["style"] = ""
    out["delivery"] = {"voice": "", "text": ""}
    try:
        import rivia_style as style
        if snapshot is not None and style.line_on():
            from rivia_delivery import delivery
            now = time.time()
            mood = {"name": snapshot["name"], "intensity": snapshot["intensity"]} if line else None
            row = _delivery_style_row(now, con) if con is not None else _delivery_style_row(now)
            out["delivery"] = delivery(row, mood, _delivery_quiet_now(now))
    except Exception:  # noqa: BLE001
        pass
    # Dec 4 (Jordan: "Yes go ahead with all of it"): 3.5 caution flags and Layer 6's earned permissions ride here
    # too. "" when there's nothing to say. Older apps ignore both fields.
    try:
        import rivia_appraisal as appraisal
        import rivia_toggles as toggles
        out["caution"] = appraisal.for_answer(con) if toggles.runs("l3") else ""
    except Exception:  # noqa: BLE001
        out["caution"] = ""
    try:
        import rivia_skills as skills
        out["permissions"] = skills.for_line(con)
    except Exception:  # noqa: BLE001
        out["permissions"] = ""
    return out


async def line_after(after=None):
    """The mood line, style, caution and permissions for one reply. When after is given, waits for the Flash read of
    that message_id first, adds read and waited_ms, and logs the line in today.db."""
    if after is None:
        return line_reply()
    # Nov 28 (Jordan: "Lets make this change"): ?after=<message_id> waits for the Flash read of the message he
    # just typed (Step 3's push included), at most rivia_line_wait.WAIT_S, then builds the line as it stands.
    import rivia_line_wait as line_wait
    read, waited_ms = await line_wait.wait_for(after)
    reply = line_reply()
    reply.update(read=read, waited_ms=waited_ms)
    # Skill tree (Dec 4): the day log keeps the line this reply got, so the dream can check she followed it.
    try:
        import rivia_memory as memory
        memory.log_line(after, reply.get("line") or "", reply.get("style") or "")
    except Exception:  # noqa: BLE001
        pass
    return reply


def routes():
    """The routes rivia_auth.build_app puts ahead of the MCP mounts."""
    # Every method lands here (405 for the rest) so none falls through to the MCP mounts.
    return [Route(SCREEN_PATH, screen, methods=ALL_METHODS), Route(SETTINGS_PATH, settings, methods=ALL_METHODS)]
