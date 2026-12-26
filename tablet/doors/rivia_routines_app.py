"""The routines screen and trigger pairing (wave 3, T179): the app door.

GET  /phone/v1/screens/routines   every routine (on or off, next run, last run) and, for one that waits for a trigger,
                                  its `trigger` field {name, state: not_chosen|waiting|ready, say}
POST /phone/v1/settings/routines  {"action": "allow_trigger" | "disallow_trigger", "routine": "<name>"}

App only (door app_button). Plain HTTP routes, never MCP tools: Rivia has no tool that pairs a routine with a trigger.
Replies carry names and states, never note text.
"""
import asyncio
from datetime import datetime, timedelta
import sqlite3

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

import rivia_routines as routines
import rivia_time as rtime
from rivia_phone_paths import ALL_METHODS

SCREEN_PATH = "/phone/v1/screens/routines"
SETTINGS_PATH = "/phone/v1/settings/routines"
DOOR = "app_button"
ACTIONS = ("allow_trigger", "disallow_trigger")
_STATUS_FOR = {"not_found": 404, "no_trigger": 409, "outside_text": 409, "not_allowed": 403}
_STATUS_WORDS = {
    "ok": "went fine",
    "running": "running now",
    "blocked": "couldn't run",
    "failed": "didn't work",
    "missed": "missed, the tablet was off",
}


def _error(code, message):
    return {"ok": False, "code": code, "error": message}


def _parse_iso(raw) -> float | None:
    if not isinstance(raw, str) or not raw:
        return None
    try:
        dt_obj = datetime.fromisoformat(raw)
        if dt_obj.tzinfo is None:
            dt_obj = dt_obj.replace(tzinfo=rtime.TZ)
        return float(dt_obj.timestamp())
    except ValueError:
        return None


def _format_when(when_ts: float, now_ts: float) -> str:
    now_d = datetime.fromtimestamp(now_ts, tz=rtime.TZ).date()
    dt_obj = datetime.fromtimestamp(when_ts, tz=rtime.TZ)
    d = dt_obj.date()
    clock_str = rtime.time_of_day(when_ts)
    if d == now_d:
        return "today, %s" % clock_str
    if d == now_d + timedelta(days=1):
        return "tomorrow, %s" % clock_str
    if d == now_d - timedelta(days=1):
        return "yesterday, %s" % clock_str
    return "%s, %s %d, %s" % (dt_obj.strftime("%a"), dt_obj.strftime("%b"), dt_obj.day, clock_str)


def _last_run_times() -> dict[str, float]:
    """Latest run timestamp per routine from routines.db without creating the file."""
    con = routines._open_ro()
    if con is None:
        return {}
    try:
        try:
            rows = con.execute(
                "select name, status, due_at, started, finished from runs "
                "where id in (select max(id) from runs group by name)"
            ).fetchall()
        except sqlite3.OperationalError:
            return {}
        out: dict[str, float] = {}
        for name, status, due_at, started, finished in rows:
            ts = None
            if status == "missed":
                ts = _parse_iso(due_at)
                if ts is None and isinstance(finished, (int, float)):
                    ts = float(finished)
            elif status == "running":
                if isinstance(started, (int, float)):
                    ts = float(started)
                else:
                    ts = _parse_iso(due_at)
            else:
                if isinstance(finished, (int, float)):
                    ts = float(finished)
                elif isinstance(started, (int, float)):
                    ts = float(started)
                else:
                    ts = _parse_iso(due_at)
            if ts is not None:
                out[str(name)] = ts
        return out
    finally:
        con.close()


def handle_get(*, door=DOOR, now=None):
    if door != DOOR:
        return 403, _error("not_allowed", "app only")
    now_ts = routines._now(now)
    items = routines.hub_status(now=now_ts)
    last_times = _last_run_times()
    out = []
    for rec in items:
        row = dict(rec)
        nd_ts = _parse_iso(row.get("next_due"))
        if nd_ts is not None:
            row["next_due"] = _format_when(nd_ts, now_ts)
        st = row.get("last_run_status")
        if isinstance(st, str) and st:
            words = _STATUS_WORDS.get(st, st)
            when_ts = last_times.get(row["name"])
            row["last_run_status"] = (
                "%s, %s" % (words, _format_when(when_ts, now_ts))
                if when_ts is not None else words
            )
        out.append(row)
    return 200, {"ok": True, "routines": out}


def handle_post(body, *, door=DOOR, now=None):
    if door != DOOR:
        return 403, _error("not_allowed", "app only")
    if not isinstance(body, dict) or body.get("action") not in ACTIONS:
        return 400, _error("bad_request", "send an action: " + ", ".join(ACTIONS))
    if body.keys() - {"action", "routine"}:
        return 400, _error("bad_request", "send only action and routine")
    if not isinstance(body.get("routine"), str) or not body["routine"]:
        return 400, _error("bad_request", "send the routine name")
    fn = routines.allow_trigger if body["action"] == "allow_trigger" else routines.disallow_trigger
    try:
        trigger = fn(body["routine"], door=door, now=now)
    except routines.RoutineTriggerError as exc:
        return _STATUS_FOR.get(exc.code, 400), _error(exc.code, str(exc))
    return 200, {"ok": True, "routine": body["routine"], "trigger": trigger}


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
