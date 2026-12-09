# rivia_admin.py (core): fixed tools on the Hub's MCP door (/hub/v1/mcp). Not rows, not renameable.
# Refactor piece 8: the hub door has exactly four tools — status, doors, calls and restart.
# Every hub call is recorded in core.db's hub_actions table (with the admin token's jti, never the token)
# and never in the calls table.
# Rivia's door (/rivia/v1/mcp) keeps its read-only copies (hub_status, list_tools and list_calls via
# install_read_only_on) unchanged until piece 9 replaces them.
import functools
import json
import os
import signal
import sqlite3
import statistics
import threading
import time
from datetime import datetime, timedelta

import rivia_battery as battery
import rivia_google as google
import rivia_store as store
import rivia_tools as tools

ADMIN_TOOLS = (
    "status",
    "doors",
    "calls",
    "restart",
)
READ_ONLY_APP_TOOLS = ("hub_status", "list_tools", "list_calls")
LAST_RESTART_KEY = "last_restart"
DOORS_WINDOW_DAYS = 7

# Tests replace this so calling restart does not kill the test process.
# The live tool starts a short timer, then SIGTERM, and the watchdog in rivia.sh
# brings the server back.
_restart_impl = None
_server_started_at = time.time()


def _now_dt(now=None):
    if now is None:
        return datetime.now(google.TZ)
    if isinstance(now, (int, float)):
        return datetime.fromtimestamp(now, tz=google.TZ)
    return now.astimezone(google.TZ) if now.tzinfo else now.replace(tzinfo=google.TZ)


def _iso(ts):
    return datetime.fromtimestamp(ts, tz=google.TZ).replace(microsecond=0).isoformat()


def _battery():
    return battery.read_battery()


def _google_status():
    try:
        tokens = google.load_tokens()
    except Exception:
        tokens = None
    if not tokens:
        return {"signed_in": False, "scopes_complete": False}
    payload = google.scopes_payload(tokens=tokens)
    return {
        "signed_in": True,
        "scopes_complete": bool(payload.get("scopes_complete")),
        "needs_relogin": not bool(payload.get("scopes_complete")),
    }


def _backup_value():
    # The backup's notes live in backup-state.db (Dec 2026); scheduler.db, their old home, is gone (install 5).
    import rivia_gcal
    return rivia_gcal.state_meta_readonly("drive_uploaded_at")


def _backup_status():
    return {"last_backup": _backup_value()}


def _selftest_status():
    # Refactor piece 2 (Dec 6): scheduling is removed, and its planner selftest with it.
    return {"scheduling": "removed"}


# ---------- Rivia's door read-only copies (unchanged until piece 9) ----------

def hub_status() -> dict:
    """Tablet hub status: clock, Google sign-in, last backup, battery."""
    now = datetime.now(google.TZ)
    data = {
        "ok": True,
        "time": now.strftime("%Y-%m-%d %H:%M"),
        "tz": "America/New_York",
    }
    data.update(_selftest_status())
    data.update(_google_status())
    data.update(_backup_status())
    data.update(google.clock_status())
    batt = _battery()
    if batt:
        data["battery"] = batt
    return data


def list_tools() -> dict:
    """Rows in the tool table (app-door tools). Admin tools are not rows."""
    return {"ok": True, "tools": tools.list_tool_rows()}


def list_calls(limit: int = 100) -> dict:
    """Recent tool calls from the calls table, newest first."""
    try:
        limit_n = int(limit)
    except (TypeError, ValueError):
        limit_n = 100
    if limit_n < 1:
        limit_n = 1
    if limit_n > 500:
        limit_n = 500
    return {"ok": True, "calls": tools.list_call_rows(limit=limit_n)}


# ---------- restart tracking and execution ----------

PLANNED_RESTART_LINE = "planned restart (restart from the hub)"


def note_planned_restart():
    """Write one line to watch.log before a restart from the hub (emotion spec Step 4.1, Jordan: "Yes").
    The watchdog then logs "server or tunnel down; restarting" like a crash; this line comes first, so the
    body-signal reader can leave that restart out. Same format as the watchdog's own lines. Never raises."""
    try:
        logs = os.path.join(store.rivia_dir(), "logs")
        os.makedirs(logs, exist_ok=True)
        with open(os.path.join(logs, "watch.log"), "a") as f:
            f.write("%s %s\n" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), PLANNED_RESTART_LINE))
    except OSError:
        pass


def _record_restart_request(now=None):
    ts = float(time.time() if now is None else now)
    requested_at = _iso(ts)
    rec = {
        "requested_at": requested_at,
        "requested_ts": ts,
        "back_at": None,
        "seconds": None,
    }
    con = tools.open_db()
    try:
        store.set_meta(con, LAST_RESTART_KEY, json.dumps(rec, separators=(",", ":")))
    finally:
        con.close()
    return requested_at


def mark_server_started(now=None):
    """Record the server's start time and mark any pending hub restart request as back."""
    global _server_started_at
    ts = float(time.time() if now is None else now)
    _server_started_at = ts
    path = store.db_path("core")
    if not os.path.exists(path):
        return None
    con = tools.open_db()
    try:
        raw = store.get_meta(con, LAST_RESTART_KEY)
        if not raw:
            return None
        try:
            rec = json.loads(raw)
        except ValueError:
            return None
        if not isinstance(rec, dict) or rec.get("back_at") is not None:
            return None
        req_ts = rec.get("requested_ts")
        seconds = round(max(0.0, ts - float(req_ts)), 1) if isinstance(req_ts, (int, float)) else None
        rec["back_at"] = _iso(ts)
        rec["seconds"] = seconds
        store.set_meta(con, LAST_RESTART_KEY, json.dumps(rec, separators=(",", ":")))
        return {
            "requested_at": rec.get("requested_at"),
            "back_at": rec["back_at"],
            "seconds": rec["seconds"],
        }
    finally:
        con.close()


def _last_restart_status():
    path = store.db_path("core")
    if not os.path.exists(path):
        return None
    con = sqlite3.connect("file:%s?mode=ro" % path, uri=True, timeout=5)
    try:
        try:
            raw = store.get_meta(con, LAST_RESTART_KEY)
        except sqlite3.OperationalError:
            return None
    finally:
        con.close()
    if not raw:
        return None
    rec = json.loads(raw)
    if not isinstance(rec, dict):
        return None
    return {
        "requested_at": rec.get("requested_at"),
        "back_at": rec.get("back_at"),
        "seconds": rec.get("seconds"),
    }


def _default_restart():
    note_planned_restart()

    def _go():
        os.kill(os.getpid(), signal.SIGTERM)
    threading.Timer(0.4, _go).start()


def schedule_restart():
    fn = _restart_impl or _default_restart
    fn()


def restart() -> dict:
    """Record a hub restart request, then restart so the watchdog brings the server back."""
    requested_at = _record_restart_request()
    schedule_restart()
    return {
        "ok": True,
        "restarting": True,
        "requested_at": requested_at,
    }


# ---------- Hub status readers (each isolated; numbers, codes and dates only) ----------

def _clock_status():
    return google.clock_status()


def _uptime_status(now=None):
    import rivia_body_signals as body
    now_ts = float(time.time() if now is None else now)
    up = body.uptime_s(rivia_dir=store.rivia_dir())
    if up is None:
        up = round(max(0.0, now_ts - _server_started_at), 1)
    return {
        "uptime_s": up,
        "started_at": _iso(_server_started_at),
    }


def _restarts_today(now=None, logs=None):
    """Unplanned watchdog restarts today in America/New_York from watch.log, skipping planned hub restarts."""
    import rivia_body_signals as body
    logs_dir = logs or os.path.join(store.rivia_dir(), "logs")
    path = os.path.join(logs_dir, "watch.log")
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8", errors="replace") as f:
        text = f.read()
    now_dt = _now_dt(now)
    today = now_dt.date()
    n = 0
    planned_at = None
    for line in text.splitlines():
        p = body.PLANNED_LINE.match(line)
        m = None if p else body.RESTART_LINE.match(line)
        if not (p or m):
            continue
        try:
            at = datetime.strptime((p or m).group(1), "%Y-%m-%d %H:%M:%S").replace(tzinfo=google.TZ)
        except ValueError:
            continue
        if p:
            planned_at = at
            continue
        if planned_at is not None and timedelta(0) <= at - planned_at <= timedelta(seconds=body.PLANNED_GRACE_S):
            planned_at = None
            continue
        if at.date() == today and at <= now_dt:
            n += 1
    return n


def _recent_errors_status():
    import rivia_health as health
    rivia_dir = store.rivia_dir()
    logs_dir = os.path.join(rivia_dir, "logs")
    rec = health.recent_errors(rivia_dir=rivia_dir, logs=logs_dir)
    failed_calls = rec.get("failed_calls")
    log = rec.get("log")
    total = len(failed_calls) if isinstance(failed_calls, list) else 0
    if isinstance(log, dict):
        for k in ("error_lines", "tracebacks", "server_5xx", "rivia_failed"):
            v = log.get(k)
            if isinstance(v, int):
                total += v
    return total


def _health_status():
    import rivia_health as health
    rivia_dir = store.rivia_dir()
    logs_dir = os.path.join(rivia_dir, "logs")
    summary = health.status_summary(
        body_db=os.path.join(rivia_dir, "body.db"),
        rivia_dir=rivia_dir,
        logs=logs_dir,
        status_file=os.path.join(rivia_dir, "state", "tailscale.json"),
    )
    vitals = dict(summary.get("vitals") or {})
    if vitals.get("temperature_c") is None or vitals.get("memory_used_pct") is None or vitals.get("storage_free_pct") is None:
        live_v = health.device_vitals(rivia_dir=rivia_dir)
        for k in ("temperature_c", "memory_used_pct", "storage_free_pct"):
            if vitals.get(k) is None:
                vitals[k] = live_v.get(k)
    ts_info = summary.get("tailscale")
    ts_state = ts_info.get("state") if isinstance(ts_info, dict) else "unknown"
    return {
        "temperature_c": vitals.get("temperature_c"),
        "memory_used_pct": vitals.get("memory_used_pct"),
        "storage_free_pct": vitals.get("storage_free_pct"),
        "tunnel": summary.get("tunnel") or "unknown",
        "tailscale": ts_state or "unknown",
        "reading": summary.get("reading") or "none",
        "reading_age_s": summary.get("reading_age_s"),
    }


def _dream_status():
    """rivia_dream's last-night meta (YYYY-MM-DD) from memory.db, read-only without creating memory.db."""
    import rivia_dream as dream
    path = store.db_path("memory")
    if not os.path.exists(path):
        return None
    con = sqlite3.connect("file:%s?mode=ro" % path, uri=True, timeout=5)
    try:
        try:
            return store.get_meta(con, dream.META_LAST)
        except sqlite3.OperationalError:
            return None
    finally:
        con.close()


def _drift_status():
    """Last weekly drift check timestamp and ok flag from drift/weekly_state.json (no prose text)."""
    import rivia_drift_weekly as drift_weekly
    st = drift_weekly.load_state()
    if not isinstance(st, dict) or not st.get("last_run"):
        return None
    return {
        "at": str(st["last_run"]),
        "ok": not bool(st.get("failing", False)),
    }


def _parts_status():
    import rivia_server as server
    return server.loaded_parts()


def _commit_status():
    import rivia_ping_app as ping_app
    return ping_app.read_commit()


def _admin_token_expiry_status():
    import rivia_auth as auth
    exp = auth.admin_token_expiry()
    if exp is None:
        return None
    return _iso(exp)


def status() -> dict:
    """Server Hub status: clock, uptime, restarts, errors, vitals, Google, backup, dream, drift, parts, commit,
    admin token expiry, and last restart. Numbers, codes and dates only; no message text."""
    now = _now_dt()
    errors = []

    def _part(name, fn):
        try:
            return fn()
        except Exception:  # noqa: BLE001
            errors.append(name)
            return None

    clock = _part("clock", _clock_status)
    uptime = _part("uptime", _uptime_status)
    restarts_today = _part("restarts_today", _restarts_today)
    recent_errors = _part("recent_errors", _recent_errors_status)
    health_data = _part("health", _health_status)
    batt = _part("battery", _battery)
    google_info = _part("google", _google_status)
    last_backup = _part("last_backup", _backup_value)
    last_dream = _part("last_dream", _dream_status)
    last_drift_check = _part("last_drift_check", _drift_status)
    parts = _part("parts", _parts_status)
    installed_commit = _part("installed_commit", _commit_status)
    admin_token_expires = _part("admin_token_expires", _admin_token_expiry_status)
    last_restart = _part("last_restart", _last_restart_status)

    return {
        "ok": True,
        "time": now.strftime("%Y-%m-%d %H:%M"),
        "tz": "America/New_York",
        "clock_ok": clock.get("clock_ok") if isinstance(clock, dict) else None,
        "clock_gap_s": clock.get("clock_gap_s") if isinstance(clock, dict) else None,
        "uptime_s": uptime.get("uptime_s") if isinstance(uptime, dict) else None,
        "started_at": uptime.get("started_at") if isinstance(uptime, dict) else None,
        "restarts_today": restarts_today,
        "recent_errors": recent_errors,
        "temperature_c": health_data.get("temperature_c") if isinstance(health_data, dict) else None,
        "memory_used_pct": health_data.get("memory_used_pct") if isinstance(health_data, dict) else None,
        "storage_free_pct": health_data.get("storage_free_pct") if isinstance(health_data, dict) else None,
        "battery": batt,
        "tunnel": health_data.get("tunnel") if isinstance(health_data, dict) else None,
        "tailscale": health_data.get("tailscale") if isinstance(health_data, dict) else None,
        "reading": health_data.get("reading") if isinstance(health_data, dict) else None,
        "reading_age_s": health_data.get("reading_age_s") if isinstance(health_data, dict) else None,
        "google": google_info,
        "last_backup": last_backup,
        "last_dream": last_dream,
        "last_drift_check": last_drift_check,
        "parts": parts,
        "installed_commit": installed_commit,
        "admin_token_expires": admin_token_expires,
        "last_restart": last_restart,
        "errors": errors,
    }


# ---------- Hub doors tool ----------

def _item_stats(rows):
    uses = len(rows)
    failures = sum(1 for r in rows if not r.get("ok"))
    ms_vals = [r["ms"] for r in rows if isinstance(r.get("ms"), (int, float)) and not isinstance(r.get("ms"), bool)]
    median_ms = float(statistics.median(ms_vals)) if ms_vals else None
    return {"uses": uses, "failures": failures, "median_ms": median_ms}


def doors() -> dict:
    """Every door (rivia, phone, hub) and its items with 7-day use count, failures and median ms."""
    import rivia_server as server
    call_rows = tools.rows_since("calls", days=DOORS_WINDOW_DAYS)
    hub_rows = tools.rows_since("hub_actions", days=DOORS_WINDOW_DAYS)

    calls_by_tool: dict[str, list] = {}
    for r in call_rows:
        calls_by_tool.setdefault(r["tool"], []).append(r)

    hub_by_tool: dict[str, list] = {}
    for r in hub_rows:
        hub_by_tool.setdefault(r["tool"], []).append(r)

    rivia_items = []
    for name in server.rivia_tool_names():
        st = _item_stats(calls_by_tool.get(name, ()))
        rivia_items.append({"name": name, **st})

    phone_items = []
    for path, log_tool in server.phone_route_entries():
        matched = calls_by_tool.get(path)
        if matched is None and log_tool:
            matched = calls_by_tool.get(log_tool, ())
        st = _item_stats(matched or ())
        phone_items.append({"name": path, **st})

    hub_items = []
    for name in ADMIN_TOOLS:
        st = _item_stats(hub_by_tool.get(name, ()))
        hub_items.append({"name": name, **st})

    return {
        "ok": True,
        "window_days": DOORS_WINDOW_DAYS,
        "doors": {
            "rivia": {"path": "/rivia/v1/mcp", "items": rivia_items},
            "phone": {"path": "/phone/v1/", "items": phone_items},
            "hub": {"path": "/hub/v1/mcp", "items": hub_items},
        },
    }


# ---------- Hub calls tool ----------

def calls(
    door: str | None = None,
    tool: str | None = None,
    failures_only: bool = False,
    limit: int = 100,
) -> dict:
    """Recent tool calls from the calls table, newest first, with optional filters."""
    try:
        limit_n = int(limit)
    except (TypeError, ValueError):
        limit_n = 100
    if limit_n < 1:
        limit_n = 1
    if limit_n > 500:
        limit_n = 500
    door_f = door.strip() if isinstance(door, str) and door.strip() else None
    tool_f = tool.strip() if isinstance(tool, str) and tool.strip() else None
    return {
        "ok": True,
        "calls": tools.list_call_rows(
            limit=limit_n,
            door=door_f,
            tool=tool_f,
            failures_only=bool(failures_only),
        ),
    }


# ---------- Registration ----------

def _log_hub(fn, name=None):
    """Wrap a hub-door tool so each call writes one row to core.db's hub_actions (never calls)."""
    name = name or fn.__name__

    @functools.wraps(fn)
    def run(*args, **kwargs):
        t0 = time.perf_counter()
        ok_flag, code = False, "internal"
        jti = None
        try:
            import rivia_auth as auth
            jti = auth.current_jti()
        except Exception:  # noqa: BLE001
            jti = None
        try:
            result = fn(*args, **kwargs)
            if isinstance(result, dict) and "ok" in result:
                ok_flag = bool(result.get("ok"))
                err = result.get("error")
                code = None if ok_flag else ((err.get("code") if isinstance(err, dict) else None) or "unreadable")
            else:
                ok_flag, code = True, None
            return result
        finally:
            try:
                tools.log_hub_action(name, ok_flag, code, int((time.perf_counter() - t0) * 1000), jti=jti)
            except Exception:  # noqa: BLE001
                pass

    return run


def install_read_only_on(mcp, door="app"):
    """hub_status, list_tools and list_calls on Rivia's door, read only (unchanged until piece 9).
    Each call goes in the call log (emotion spec Step 4.1), so her response time and failures include them."""
    mcp.tool()(tools.log_fixed(hub_status, door))
    mcp.tool()(tools.log_fixed(list_tools, door))
    mcp.tool()(tools.log_fixed(list_calls, door))


def install_on(mcp):
    """Register the four fixed hub tools (status, doors, calls, restart) on the hub FastMCP app."""
    mcp.tool()(_log_hub(status, "status"))
    mcp.tool()(_log_hub(doors, "doors"))
    mcp.tool()(_log_hub(calls, "calls"))
    mcp.tool()(_log_hub(restart, "restart"))
