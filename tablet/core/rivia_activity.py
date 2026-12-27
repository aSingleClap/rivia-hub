"""rivia_activity.py (core): one read-only view of what is running, scheduled, done and waiting on Jordan (T160).

Spec: coord/specs/w2-activity.md. The phone app shows it on one screen (GET /phone/v1/screens/activity), and Rivia
has one reading tool over the same data (`my_activity`, see tool_my_activity).

Rules kept here (each has a test in tests/test_activity.py):
  - Read-only. Every database is opened with mode=ro and only when its file already exists; nothing is created,
    migrated, expired or marked seen. Where an existing module's read function would write (the connector pending
    list expires rows, the triggers store migrates), this file reads the table itself.
  - This is the owner's own screen, so it names things as the Approvals and Triggers screens do: a goal's name, a
    trigger's name with its describe() sentence, a blueprint's goal text (same 120 cut as the approvals feed), an
    agent job's goal (first line, 120), a routine's label, and a Confirm card's tool label from its manifest summary.
    Never shown: chat messages, email content, action arguments, Confirm summaries, sensing data (place ids, Wi-Fi
    names), run notes, results or model answers. A row filed after outside text starts "From outside text: ".
  - Rivia's tool (tool_my_activity) uses the same names, except rows marked untrusted, which become a generic line.
  - A source that fails is left out and named in "unavailable"; the view never fails because one source did.
Every item: {id: "<source>:<id>", source, title (<=120), detail (<=200), at (unix), state, open (app screen)}."""
import json
import os
import re
import sqlite3
import threading
import time
from contextlib import closing
from datetime import datetime, time as dtime, timedelta
from pathlib import Path

import rivia_agent_jobs as agent_jobs
import rivia_builder as builder
import rivia_connectors as connectors
import rivia_followups as followups
import rivia_routines as rt
import rivia_rules as rules
import rivia_store as store
import rivia_taint as taint
import rivia_time as rtime
import rivia_triggers as triggers

SOURCES = ("routine", "goal", "agent_job", "trigger", "reminder", "confirm", "blueprint", "followup", "other")
OPEN_SCREENS = ("approvals", "job_log", "triggers", "followups", "reminders", "connectors", "none")
DONE_DAYS = 7
DONE_MAX = 50
SCHEDULED_MAX = 30
REMINDER_MAX = 5
REMINDER_CACHE_S = 300   # his reminders are kept in memory this long
REMINDER_WAIT_S = 2      # a slow Google read never holds the screen longer than this
TITLE_MAX = 120
DETAIL_MAX = 200
TOOL_MAX_PER_LIST = 10
_NAME_RE = re.compile(r"^[a-z0-9_]{1,64}$")
_ROUTINE_DONE = {"ok": "Finished fine", "failed": "Failed", "missed": "Missed (Rivia wasn't running then)",
                 "blocked": "Blocked by a safety rule"}


# ---------- reading helpers (read-only, never create) ----------

def _rows(path, sql, args=()):
    """Rows from an existing database file, read-only. No file, or no such table: nothing."""
    if not os.path.isfile(path):
        return []
    con = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
    try:
        try:
            return con.execute(sql, args).fetchall()
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc):
                return []
            raise
    finally:
        con.close()


# A pair of coordinates ("40.7128, -74.0060") is sensing data: it never stays in a title or detail, on either surface.
_COORD_RE = re.compile(r"[-+]?\d{1,3}\.\d{2,}\s*[,;/]?\s*[-+]?\d{1,3}\.\d{2,}")


def _clip(text, limit):
    return " ".join(_COORD_RE.sub("", str(text)).split())[:limit]


OUTSIDE_PREFIX = "From outside text: "


def _item(source, ident, title, detail, at, state, open_screen, untrusted=False):
    title = _clip(title, TITLE_MAX) or "Untitled"
    if untrusted:
        title = (OUTSIDE_PREFIX + title)[:TITLE_MAX]
    return {"id": "%s:%s" % (source, ident), "source": source, "title": title,
            "detail": _clip(detail, DETAIL_MAX), "at": int(at or 0), "state": state, "open": open_screen,
            "_u": bool(untrusted)}


def _routines_db():
    return rt.db_path()


def _agent_word(agent):
    return agent.capitalize() if agent in agent_jobs.AGENTS else "Agent"


def _kind_word(kind):
    return kind if kind in agent_jobs.LIMITS else "work"


# ---------- sources: each returns {"waiting": [], "running": [], "scheduled": [], "done": []} ----------

def _empty():
    return {"waiting": [], "running": [], "scheduled": [], "done": []}


def _blueprints(now):
    out = _empty()
    for req in builder.list_requests(statuses=builder.WAITING_STATUSES, limit=None):
        status = req["status"]
        detail = ("This plan needs your decision." if status == "needs_jordan"
                  else "Checked and waiting for your yes.")
        out["waiting"].append(_item("blueprint", req["id"], str(req["goal"])[:120], detail, req["at"], status,
                                    "approvals", untrusted=bool(req.get("after_outside_text", False))))
    # After his yes a plan leaves Approvals. It stays in sight here until it is built (Jordan, Dec 25: "where is it in the app").
    for req in builder.list_requests(statuses=("approved", "imported", "done"), limit=None):
        status, at = req["status"], req["decided_at"] or req["at"]
        if status == "done" and at < now - DONE_DAYS * 86400:
            continue
        detail = {"approved": "You said yes. Claude Code builds it the next time you work with it.",
                  "imported": "It's being built by Claude Code.",
                  "done": "It's built. New pieces arrive switched off: you turn them on under Connectors."}[status]
        out["done" if status == "done" else "running"].append(
            _item("blueprint", req["id"], str(req["goal"])[:120], detail, at, "ok" if status == "done" else status,
                  "connectors" if status == "done" else "none", untrusted=bool(req.get("after_outside_text", False))))
    return out


def _goals(now):
    out = _empty()
    path = _routines_db()
    last = "(select max(r.at) from job_runs r where r.job_id=j.id)"
    sql = ("select j.id, j.status, j.created, j.approved_at, %s, j.name, j.untrusted from jobs j where j.kind='goal' and "
           "(j.status in ('pending','ready','running','waiting','paused') or "
           "(j.status in ('done','stopped') and %s >= ?))" % (last, last))
    for jid, status, created, approved, ran, name, untrusted in _rows(path, sql, (now - DONE_DAYS * 86400,)):
        label = name or "Goal #%s" % jid
        u = bool(untrusted)
        if status == "pending":
            out["waiting"].append(_item("goal", jid, label, "A suggested goal waits for your yes.", created,
                                        "suggested", "approvals", u))
        elif status == "paused":
            out["waiting"].append(_item("goal", jid, label, "Paused; it needs your okay to go on.",
                                        ran or approved or created, "paused", "job_log", u))
        elif status == "running":
            out["running"].append(_item("goal", jid, label, "Working through its steps now.",
                                        ran or approved or created, "running", "job_log", u))
        elif status == "waiting":
            out["running"].append(_item("goal", jid, label, "Waiting for a Confirm card you tap.",
                                        ran or approved or created, "waiting_confirm", "job_log", u))
        elif status == "ready":
            out["scheduled"].append(_item("goal", jid, label, "Approved; starting soon.",
                                          now, "ready", "job_log", u))
        else:
            word = "Finished" if status == "done" else "Stopped"
            out["done"].append(_item("goal", jid, label, "%s." % word, ran, "ok" if status == "done" else "stopped",
                                     "job_log", u))
    return out


def _agent_job_rows(now):
    out = _empty()
    sql = ("select id, agent, kind, status, created, started_at, finished_at, goal, by from agent_jobs where "
           "status in ('waiting_jordan','planning','plan_ready','running','queued','approved') or "
           "(status in ('done','failed') and finished_at >= ?)")
    for jid, agent, kind, status, created, started, finished, goal, by in _rows(_routines_db(), sql,
                                                                                (now - DONE_DAYS * 86400,)):
        # Her own jobs are named by number: the first line of a goal she filed may quote a message or an email. Only a
        # job Jordan wrote himself in the app is named by his own words.
        lines = str(goal or "").strip().splitlines() if by == "jordan" else []
        label = (lines[0][:120] if lines else "") or "Coding job #%s" % jid
        if status == "waiting_jordan":
            out["waiting"].append(_item("agent_job", jid, label, "Waiting for your yes before it starts.", created,
                                        "waiting_jordan", "approvals"))
        elif status == "planning":
            out["running"].append(_item("agent_job", jid, label, "Being planned; nothing runs yet.", created,
                                        "planning", "job_log"))
        elif status == "plan_ready":
            out["waiting"].append(_item("agent_job", jid, label, "The plan is ready for your yes.", created,
                                        "plan_ready", "approvals"))
        elif status == "running":
            out["running"].append(_item("agent_job", jid, label, "Running now.", started or created, "running",
                                        "job_log"))
        elif status in ("queued", "approved"):
            out["running"].append(_item("agent_job", jid, label, "Approved and lined up to start.", created, "queued",
                                        "job_log"))
        else:
            ok = status == "done"
            out["done"].append(_item("agent_job", jid, label, "Finished fine." if ok else "Failed.",
                                     finished or created, "ok" if ok else "failed", "job_log"))
    return out


def _routine_rows(now):
    out = _empty()
    for rec in rt.hub_status(now=now):
        if not (rec.get("valid") and rec.get("on") and rec.get("next_due")):
            continue
        due = datetime.fromisoformat(rec["next_due"]).timestamp()
        label = rec.get("label") or "Routine"
        out["scheduled"].append(_item("routine", rec["name"], label, "Next run of this routine.", due,
                                      "scheduled", "none"))
    sql = ("select id, name, status, coalesce(finished, started) from runs where "
           "coalesce(finished, started) >= ? order by coalesce(finished, started) desc, id desc limit ?")
    labels = {r["name"]: r["label"] for r in rt.loaded_routines()}
    for rid, name, status, at in _rows(_routines_db(), sql, (now - DONE_DAYS * 86400, DONE_MAX)):
        label = labels.get(name) or "A routine"
        words = _ROUTINE_DONE.get(status)
        out["done"].append(_item("routine", "%s" % rid, label, words or "Ended.", at,
                                 "ok" if status == "ok" else "failed", "none"))
    return out


def _trigger_rows(now):
    out = _empty()
    path = triggers.db_path()
    sql = ("select id, name, when_kind, \"when\", author, status, created_at from triggers "
           "where status in ('active','suggested')")
    on = triggers.is_on()
    for tid, name, when_kind, raw, author, status, created in _rows(path, sql):
        label = name or "Trigger #%s" % tid
        try:
            when = json.loads(raw)
        except ValueError:
            when = {}
        if when_kind == "wifi":   # the network name is sensing data: say what it does without naming it
            about = "when you connect to or leave a saved Wi-Fi network"
        else:
            about = triggers.describe({"when_kind": when_kind, "when": when})
        if status == "suggested":
            who = "Rivia suggested" if author == "rivia" else "You asked Rivia to add"
            out["waiting"].append(_item("trigger", tid, label, "%s this trigger, %s. It waits for your yes." % (who, about),
                                        created, "suggested", "triggers"))
        elif status == "active" and on and when_kind == "time":
            try:
                nxt = rt.next_due({"weekly": {"days": list(when["days"]), "at": when["at"]}}, now=now)
            except (ValueError, KeyError, TypeError):
                nxt = None
            if nxt is not None:
                detail = ("%s." % (about[:1].upper() + about[1:])) if about else ""
                out["scheduled"].append(_item("trigger", tid, label, detail,
                                              nxt.timestamp(), "scheduled", "triggers"))
    return out


def _followup_next(row, now):
    """When the follow-ups scheduler will next raise this item, or None when it never will. Asked of the scheduler's own
    rules (rivia_followups._topic_due / _promise_due, which count New York calendar days and his set times), never
    recomputed here: each New York day from today on is tried at the moments a rule can turn true (midnight, the set
    time of day, the exact due time)."""
    due_fn = followups._topic_due if row["kind"] == "topic" else followups._promise_due
    if due_fn(row, now):
        return now
    first = rtime.dt(now).date()
    for offset in range(0, 40):
        day = first + timedelta(days=offset)
        marks = [datetime.combine(day, dtime(0, 0), tzinfo=rtime.TZ)]
        if row["due_at"] is not None:
            local = rtime.dt(row["due_at"])
            marks.append(datetime.combine(day, dtime(local.hour, local.minute), tzinfo=rtime.TZ))
            if local.date() == day:
                marks.append(local)
        for mark in sorted(marks):
            ts = mark.timestamp()
            if ts > now and due_fn(row, ts):
                return ts
    return None


def _followup_rows(now):
    """Wave 1 (T157): active topics and promises that WILL be raised are 'scheduled', at the time the follow-ups
    scheduler will really raise them. Muted items (or muted kinds), a one-time topic already raised, and a promise
    raised its maximum number of times are left out. Read-only (routines.db opened mode=ro)."""
    out = _empty()
    path = _routines_db()
    if not os.path.isfile(path):
        return out
    cols = ("id, kind, text, due_at, every_days, author, status, muted_until, last_raised, raised_count, "
            "created_at, done_at")
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
        db.row_factory = sqlite3.Row
        if not followups._has_table(db, "followups"):
            return out
        _on, kind_mutes, _day = followups._read_settings_and_mutes(db, now)
        rows = db.execute("select %s from followups where status='active' and kind in ('topic','promise') "
                          "order by id" % cols).fetchall()
    for row in rows:
        if followups._row_muted(row, kind_mutes, now):
            continue
        at = _followup_next(row, now)
        if at is None:
            continue
        about = ("A topic you wanted Rivia to bring up." if row["kind"] == "topic"
                 else "A promise Rivia is keeping track of.")
        out["scheduled"].append(_item("followup", row["id"], row["text"], about, at, "scheduled", "followups"))
    return out


def _tool_label(connector, tool):
    """The tool's plain label from its manifest summary (never the card's own summary or arguments)."""
    try:
        text = connectors._TOOL_RUNNERS[tool]["summary"]
        if connectors._TOOL_RUNNERS[tool].get("connector") == connector and isinstance(text, str) and text.strip():
            return text.strip()
    except (KeyError, TypeError):
        pass
    return None


def _confirm_rows(now):
    out = _empty()
    sql = ("select id, connector, tool, created_at from connector_pending where state='pending' and expires_at > ? "
           "order by created_at asc, rowid asc")
    for pid, name, tool, created in _rows(store.db_path("core"), sql, (now,)):
        label = _tool_label(name, tool)
        if label is None:
            label = "An action"
            if isinstance(name, str) and _NAME_RE.match(name):
                try:
                    label = connectors.connector_label(name)
                except Exception:  # noqa: BLE001  a label problem must not hide the card
                    label = name.replace("_", " ")
        label = label[:1].upper() + label[1:]          # the tools' own summaries start small ("add a calendar event")
        out["waiting"].append(_item("confirm", pid, label, "An action waits for you to tap Confirm.", created,
                                    "pending", "connectors"))
    return out


_REMINDER_CACHE = {"at": None, "rows": []}
_REMINDER_LOCK = threading.Lock()


def _read_reminders(box):
    """Runs on its own thread. Reads his reminder list through the calendar connector as background work
    (origin "proactive", and no call-log row at all, so it is never her tool use) and (taint.no_mark, this thread only) never starts the
    ten-minute rule; marks from other threads still count."""
    try:
        import rivia_registry as registry
        with taint.no_mark(), rules.origin_context("proactive"):
            entry = registry.entry_by_name("calendar_reminder_list")
            if entry is None or entry.fn is None:
                raise RuntimeError("no reminder list")
            # the same guarded path as her door (switch, permission, rules), but no call-log row: a screen read leaves no trace
            res = registry._wrap_entry_fn(entry, door="app", log_calls=False)(days=30)
        if not isinstance(res, dict) or res.get("ok") is not True or not isinstance(res.get("reminders"), list):
            box["error"] = "reminder list not available"
        else:
            box["reminders"] = res["reminders"]
    except Exception as exc:  # noqa: BLE001
        box["error"] = type(exc).__name__
    finally:
        box["done"] = True


def _reminder_rows(now):
    """His next reminders (the Rivia Reminders calendar, through the calendar connector's own list): at most 5, soonest
    first, kept 5 minutes. Calendar off, no permission or Google slower than 2 seconds: raises, so "reminder" goes
    under "unavailable" and the rest of the screen still comes at once."""
    out = _empty()
    with _REMINDER_LOCK:
        fresh = _REMINDER_CACHE["at"] is not None and 0 <= time.time() - _REMINDER_CACHE["at"] < REMINDER_CACHE_S
        cached = list(_REMINDER_CACHE["rows"]) if fresh else None
    if cached is None:
        box = {}
        worker = threading.Thread(target=_read_reminders, args=(box,), daemon=True)
        worker.start()
        worker.join(REMINDER_WAIT_S)
        if not box.get("done") or "reminders" not in box:
            raise RuntimeError("reminders not available")
        cached = []
        for r in box["reminders"]:
            try:
                start = datetime.fromisoformat(str(r["start"]).strip().replace("Z", "+00:00"))
                if start.tzinfo is None:
                    start = start.replace(tzinfo=rtime.TZ)
                cached.append((start.timestamp(), r.get("id"), r.get("title"), bool(r.get("from_others"))))
            except (KeyError, TypeError, ValueError):
                continue
        cached.sort(key=lambda t: (t[0], str(t[1])))
        cached = cached[:REMINDER_MAX]
        with _REMINDER_LOCK:
            _REMINDER_CACHE["at"], _REMINDER_CACHE["rows"] = time.time(), list(cached)
    for at, rid, title, from_others in cached:
        out["scheduled"].append(_item("reminder", rid, title, "A reminder you set.", at, "scheduled", "reminders",
                                      untrusted=from_others))
    return out


_SOURCE_FUNCS = (
    ("blueprints", _blueprints), ("goals", _goals), ("agent_jobs", _agent_job_rows), ("routines", _routine_rows),
    ("triggers", _trigger_rows), ("followups", _followup_rows), ("confirms", _confirm_rows),
    ("reminder", _reminder_rows),
)


# ---------- the view ----------

def _badge_kind(item):
    """True for the kinds the approvals badge counts (blueprints, goal and trigger suggestions, agent jobs)."""
    return item["source"] in ("blueprint", "agent_job") or item["state"] == "suggested"


def _build(now=None):
    ts = rt._now(now)
    lists = _empty()
    unavailable = []
    for name, func in _SOURCE_FUNCS:
        try:
            got = func(ts)
        except Exception:  # noqa: BLE001  one broken source never breaks the view
            unavailable.append(name)
            continue
        for key in lists:
            lists[key].extend(got[key])
    by_newest = lambda i: (-i["at"], i["id"])  # noqa: E731
    waiting = sorted(lists["waiting"], key=by_newest)
    running = sorted(lists["running"], key=by_newest)
    scheduled = sorted(lists["scheduled"], key=lambda i: (i["at"], i["id"]))[:SCHEDULED_MAX]
    done = sorted((i for i in lists["done"] if i["at"] >= ts - DONE_DAYS * 86400), key=by_newest)[:DONE_MAX]
    return {
        "ok": True, "now": int(ts), "waiting": waiting, "running": running, "scheduled": scheduled, "done": done,
        "counts": {"waiting": len(waiting), "running": len(running), "scheduled": len(scheduled), "done": len(done),
                   "badge": sum(1 for i in waiting if _badge_kind(i))},
        "unavailable": unavailable,
    }


def _strip(items):
    return [{k: v for k, v in i.items() if k != "_u"} for i in items]


def view(now=None):
    full = _build(now)
    for key in ("waiting", "running", "scheduled", "done"):
        full[key] = _strip(full[key])
    return full


_GENERIC_SOURCE = {"goal": "goal", "blueprint": "blueprint", "agent_job": "agent job", "trigger": "trigger",
                   "routine": "routine", "reminder": "reminder", "confirm": "action", "followup": "follow-up"}


def tool_my_activity(now=None):
    """Rivia's one reading tool: the same view, at most 10 items a list. Rows marked untrusted (filed after outside
    text) get a generic title, so outside words never reach her through this tool."""
    full = _build(now)
    for key in ("waiting", "running", "scheduled", "done"):
        kept = []
        for item in full[key][:TOOL_MAX_PER_LIST]:
            if item["_u"]:
                # what Gemini sees: the kind, never the words
                kind = _GENERIC_SOURCE.get(item["source"], "item")
                item = dict(item, title="%s %s from outside text" % ("An" if kind[0] in "aeiou" else "A", kind),
                            detail="")
            kept.append(item)
            if item["source"] == "reminder" and item["_u"]:
                taint.mark("outside_text")   # a reminder somebody else made is outside text once SHE reads it
        full[key] = _strip(kept)
    return full
