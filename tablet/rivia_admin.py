# rivia_admin.py (core): fixed tools on the Hub's MCP door (/hub/v1/mcp). Not rows, not renameable.
# hub_status, list_tools and list_calls are read-only and are also put on the app door
# (install_read_only_on); restart_server stays admin-only.
# Refactor piece 2, install 5 (Jordan, Dec 6: "All of the scheduling stuff"): the settings store and the approval
# queue are gone, and with them get_settings, set_setting, list_changes, approve_change, reject_change, undo_change
# and list_actions.
import os
import signal
import threading
from datetime import datetime

import rivia_battery as battery
import rivia_google as google
import rivia_store as store
import rivia_tools as tools

ADMIN_TOOLS = (
    "hub_status",
    "list_tools",
    "list_calls",
    "restart_server",
)
READ_ONLY_APP_TOOLS = ("hub_status", "list_tools", "list_calls")

# Tests replace this so calling restart_server does not kill the test process.
# The live tool starts a short timer, then SIGTERM, and the watchdog in rivia.sh
# brings the server back (Yrden expects /health 200 in about 90 s).
_restart_impl = None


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


def _backup_status():
    # The backup's notes live in backup-state.db (Dec 2026); scheduler.db, their old home, is gone (install 5).
    import rivia_gcal
    return {"last_backup": rivia_gcal.state_meta_readonly("drive_uploaded_at")}


def _selftest_status():
    # Refactor piece 2 (Dec 6): scheduling is removed, and its planner selftest with it (the Hub page skips a
    # missing selftest_ok)
    return {"scheduling": "removed"}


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


PLANNED_RESTART_LINE = "planned restart (restart_server from the hub)"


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


def _default_restart():
    note_planned_restart()

    def _go():
        os.kill(os.getpid(), signal.SIGTERM)
    threading.Timer(0.4, _go).start()


def schedule_restart():
    fn = _restart_impl or _default_restart
    fn()


def restart_server() -> dict:
    """Exit so the watchdog in rivia.sh can start the server again (about a minute)."""
    schedule_restart()
    return {
        "ok": True,
        "restarting": True,
        "message": "Server is restarting. /health should return 200 again in about a minute.",
    }


def install_read_only_on(mcp, door="app"):
    """hub_status, list_tools and list_calls on another door (the app door), read only. Each call goes in
    the call log (emotion spec Step 4.1), so her response time and failures include them. The admin door's
    copies are the Server Hub's, not hers, and stay unlogged."""
    mcp.tool()(tools.log_fixed(hub_status, door))
    mcp.tool()(tools.log_fixed(list_tools, door))
    mcp.tool()(tools.log_fixed(list_calls, door))


def install_on(mcp):
    """Register the fixed admin tools on the admin FastMCP app."""
    mcp.tool()(hub_status)
    mcp.tool()(list_tools)
    mcp.tool()(list_calls)
    mcp.tool()(restart_server)
