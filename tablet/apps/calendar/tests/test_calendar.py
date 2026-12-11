"""Calendar app tests: every tool, URL, sendUpdates=none, summary_fn, log note/details,
bad_input, not_found, calendar_http, wrapper Confirm flow, missing write scope before Confirm
and during decide_pending, loader validation from tablet/apps, and HARD_WORDS mode-1 cap.

Throwaway RIVIA_DIR and temp token file; fakes kit.google_request; never touches ~/rivia, ~/.rivia or Google.
    python tablet/apps/calendar/tests/test_calendar.py
"""
import importlib.util
import json
import os
import sqlite3
import sys
import tempfile
import time
import urllib.parse

APP_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
TABLET_DIR = os.path.abspath(os.path.join(APP_DIR, "..", ".."))
TESTS_DIR = os.path.join(TABLET_DIR, "tests")
if TESTS_DIR not in sys.path:
    sys.path.insert(0, TESTS_DIR)

import _paths  # noqa: E402
_paths.add_code_to_path()

TMP = tempfile.mkdtemp()
DOT = os.path.join(TMP, "dot")
os.makedirs(DOT, mode=0o700)
RIVIA_DIR = os.path.join(TMP, "rivia")
os.makedirs(os.path.join(RIVIA_DIR, "logs"), exist_ok=True)
os.makedirs(os.path.join(RIVIA_DIR, "state"), exist_ok=True)
TEMP_TOKEN_FILE = os.path.join(DOT, "google_token.json")

os.environ.update(
    RIVIA_DIR=RIVIA_DIR,
    RIVIA_HOME=RIVIA_DIR,
    RIVIA_DOTDIR=DOT,
    HOME=TMP,
    RIVIA_GOOGLE_TOKEN_PATH=TEMP_TOKEN_FILE,
)
os.environ.pop("RIVIA_APPS", None)
os.environ.pop("RIVIA_APPS_DIR", None)

import rivia_appkit as kit  # noqa: E402
import rivia_apps as apps  # noqa: E402
import rivia_apps_settings as apps_settings  # noqa: E402
import rivia_registry as reg  # noqa: E402
import rivia_toggles as toggles  # noqa: E402

# Load calendar_app.py directly by file path (same mechanism as loader)
_spec = importlib.util.spec_from_file_location("calendar_app_test_mod", os.path.join(APP_DIR, "calendar_app.py"))
cal = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cal)

SCOPE_READ = "https://www.googleapis.com/auth/calendar.events.readonly"
SCOPE_WRITE = "https://www.googleapis.com/auth/calendar.events.owned"
SCOPE_DRIVE = "https://www.googleapis.com/auth/drive.file"
EVENTS_URL = "https://www.googleapis.com/calendar/v3/calendars/primary/events"

FAILED = 0
CHECKS = 0


def ok(cond, label):
    global FAILED, CHECKS
    CHECKS += 1
    if cond:
        print("  ok ·", label)
    else:
        print("FAIL ·", label)
        FAILED += 1


def write_fake_scopes(scopes):
    with open(TEMP_TOKEN_FILE, "w", encoding="utf-8") as fh:
        json.dump(
            {
                "refresh_token": "fake-refresh-not-real",
                "access_token": "fake-access-not-real",
                "expiry": int(time.time()) + 3600,
                "scope": " ".join(scopes),
                "token_type": "Bearer",
            },
            fh,
        )


class FakeGoogle:
    """Replaces kit.google_request, records calls, and serves canned responses."""

    def __init__(self):
        self.calls = []
        self.handler = None

    def __call__(self, app, method, url, *, params=None, body=None, scopes=(), timeout_s=None):
        rec = {
            "timeout_s": timeout_s,
            "app": app,
            "method": method,
            "url": url,
            "params": dict(params) if params is not None else None,
            "body": body,
            "scopes": list(scopes),
        }
        self.calls.append(rec)
        if self.handler is not None:
            return self.handler(rec)
        return 200, {}


FAKE = FakeGoogle()
ORIG_GOOGLE_REQUEST = kit.google_request
kit.google_request = FAKE

try:
    # =========================================================================
    print("1. Manifest validation, AST guard, README length, and loader from tablet/apps")
    # =========================================================================
    manifest_raw = json.load(open(os.path.join(APP_DIR, "manifest.json"), encoding="utf-8"))
    norm = apps.validate_manifest(manifest_raw, APP_DIR)
    ok(norm["name"] == "calendar" and norm["label"] == "Calendar" and norm["version"] == "1.0.0"
       and norm["switch_title"] == "Calendar app" and norm["remember_default"] == "details"
       and norm["google_scopes"] == [SCOPE_READ, SCOPE_WRITE],
       "manifest passes validate_manifest with expected metadata and scopes")

    tool_map = {t["name"]: t for t in norm["tools"]}
    ok(list(tool_map.keys()) == [
        "calendar_list_events",
        "calendar_find_free_time",
        "calendar_add_event",
        "calendar_change_event",
        "calendar_delete_event",
    ], "manifest declares all five calendar tools")
    ok(tool_map["calendar_list_events"]["needs_scopes"] == [SCOPE_READ]
       and tool_map["calendar_find_free_time"]["needs_scopes"] == [SCOPE_READ]
       and tool_map["calendar_add_event"]["needs_scopes"] == [SCOPE_WRITE]
       and tool_map["calendar_change_event"]["needs_scopes"] == [SCOPE_WRITE]
       and tool_map["calendar_delete_event"]["needs_scopes"] == [SCOPE_WRITE],
       "per-tool needs_scopes match read vs write scopes")

    readme_lines = [
        l for l in open(os.path.join(APP_DIR, "README.md"), encoding="utf-8").read().splitlines()
        if l.strip()
    ]
    ok(3 <= len(readme_lines) <= 6 and "HARD_WORDS" in "\n".join(readme_lines),
       "README.md is 3-6 lines (%d) and notes HARD_WORDS on calendar_delete_event" % len(readme_lines))

    scan_hits = apps.scan_py_imports(os.path.join(APP_DIR, "calendar_app.py"), APP_DIR)
    ok(scan_hits == [], "calendar_app.py passes AST import and tripwire guard: %s" % scan_hits)

    # Load from real tablet/apps
    loaded_list = apps.load_all()
    by_app = {a["name"]: a for a in loaded_list}
    ok("calendar" in by_app and by_app["calendar"]["ok"] is True
       and by_app["calendar"]["error"] is None
       and by_app["calendar"]["switch"] is False
       and len(by_app["calendar"]["tools"]) == 5,
       "loader loads calendar from tablet/apps with switch off and 5 tools: %s" % by_app.get("calendar"))
    ok(set(reg.listed_names()) == {"check_myself", "my_tools", "my_recent_tool_use"},
       "with app.calendar OFF (default), Rivia's door still lists only the 3 built-ins")

    # =========================================================================
    print("2. calendar_list_events: single day, range, normalization, log, no raw JSON/descriptions")
    # =========================================================================
    FAKE.calls.clear()

    def _list_handler(rec):
        return 200, {
            "kind": "calendar#events",
            "items": [
                {
                    "id": "ev-standup",
                    "status": "confirmed",
                    "summary": "Standup",
                    "description": "PRIVATE SECRET NOTES DO NOT EXPOSE",
                    "htmlLink": "https://calendar.google.com/secret",
                    "start": {"dateTime": "2026-12-12T09:00:00-05:00"},
                    "end": {"dateTime": "2026-12-12T09:30:00-05:00"},
                },
                {
                    "id": "ev-dentist",
                    "status": "confirmed",
                    "summary": "Dentist",
                    "location": "Main St",
                    "description": "Bring insurance card",
                    "start": {"dateTime": "2026-12-12T15:00:00-05:00"},
                    "end": {"dateTime": "2026-12-12T16:00:00-05:00"},
                },
                {
                    "id": "ev-cancelled",
                    "status": "cancelled",
                    "summary": "Should be skipped",
                    "start": {"dateTime": "2026-12-12T12:00:00-05:00"},
                    "end": {"dateTime": "2026-12-12T13:00:00-05:00"},
                },
                {
                    "id": "ev-allday",
                    "status": "confirmed",
                    "summary": "Holiday",
                    "start": {"date": "2026-12-12"},
                    "end": {"date": "2026-12-13"},
                },
            ],
        }

    FAKE.handler = _list_handler
    res_list = cal.list_events("2026-12-12")
    ok(len(FAKE.calls) == 1 and FAKE.calls[0]["method"] == "GET"
       and FAKE.calls[0]["url"] == EVENTS_URL
       and FAKE.calls[0]["scopes"] == [SCOPE_READ]
       and FAKE.calls[0]["params"]["singleEvents"] == "true"
       and FAKE.calls[0]["params"]["orderBy"] == "startTime"
       and FAKE.calls[0]["params"]["maxResults"] == "100"
       and FAKE.calls[0]["params"]["timeMin"] == "2026-12-12T00:00:00-05:00"
       and FAKE.calls[0]["params"]["timeMax"] == "2026-12-13T00:00:00-05:00",
       "list_events calls primary/events with NY offsets, singleEvents, orderBy, maxResults=100, read scope")
    ok(res_list["ok"] is True and res_list["count"] == 3
       and all(set(e.keys()) == {"id", "title", "start", "end", "all_day", "location"} for e in res_list["events"])
       and "PRIVATE SECRET NOTES" not in json.dumps(res_list)
       and "Bring insurance" not in json.dumps(res_list)
       and "htmlLink" not in json.dumps(res_list),
       "list_events normalizes events cleanly and drops cancelled items, descriptions, and raw Google JSON")
    ok(res_list["log"]["note"] == "Checked the calendar for Sat Dec 12."
       and res_list["log"]["details"] == "3 events: 9:00 AM Standup; 3:00 PM Dentist (Main St); All day Holiday",
       "list_events single-day log note and details match spec: %s" % res_list["log"])

    # Multi-day range (Dec 12-14)
    FAKE.calls.clear()
    res_range = cal.list_events("2026-12-12", "2026-12-14")
    ok(res_range["ok"] is True
       and FAKE.calls[0]["params"]["timeMax"] == "2026-12-15T00:00:00-05:00"
       and res_range["log"]["note"] == "Checked the calendar for Dec 12-14.",
       "list_events multi-day range sets inclusive timeMax and '<Dec 12-14>' log note: %s" % res_range["log"])

    # =========================================================================
    print("3. calendar_find_free_time: gaps, all-day ignored, overlapping merged, no freebusy")
    # =========================================================================
    FAKE.calls.clear()

    def _free_handler(rec):
        return 200, {
            "items": [
                {
                    "id": "ev-ad",
                    "summary": "Conference All Day",
                    "start": {"date": "2026-12-15"},
                    "end": {"date": "2026-12-16"},
                },
                {
                    "id": "ev-1",
                    "summary": "Morning block",
                    "start": {"dateTime": "2026-12-15T10:30:00-05:00"},
                    "end": {"dateTime": "2026-12-15T12:00:00-05:00"},
                },
                {
                    "id": "ev-2",
                    "summary": "Overlapping lunch",
                    "start": {"dateTime": "2026-12-15T11:30:00-05:00"},
                    "end": {"dateTime": "2026-12-15T13:00:00-05:00"},
                },
                {
                    "id": "ev-3",
                    "summary": "Quick 15m check",
                    "start": {"dateTime": "2026-12-15T13:15:00-05:00"},
                    "end": {"dateTime": "2026-12-15T13:30:00-05:00"},
                },
            ],
        }

    FAKE.handler = _free_handler
    res_free = cal.find_free_time("2026-12-15", start_hour=9, end_hour=18, min_minutes=30)
    ok(len(FAKE.calls) == 1 and FAKE.calls[0]["url"] == EVENTS_URL and "freeBusy" not in FAKE.calls[0]["url"]
       and FAKE.calls[0]["scopes"] == [SCOPE_READ],
       "find_free_time uses primary/events read (no freebusy call)")
    ok(res_free["ok"] is True and res_free["free"] == [
        {"start": "09:00", "end": "10:30", "minutes": 90},
        {"start": "13:30", "end": "18:00", "minutes": 270},
    ], "find_free_time ignores all-day events, merges overlaps, filters <30m gaps: %s" % res_free["free"])
    ok(res_free["log"]["note"] == "Looked for free time on Tue Dec 15."
       and res_free["log"]["details"] == "9:00-10:30 AM; 1:30-6:00 PM",
       "find_free_time log note and details match spec: %s" % res_free["log"])

    # =========================================================================
    print("4. calendar_add_event: timed + default 1h, all-day, sendUpdates=none, no attendees, summary & log")
    # =========================================================================
    ok(cal.add_event_summary("Dentist", "2026-12-15T15:00") == "Add 'Dentist' on Tue Dec 15, 3:00-4:00 PM",
       "add_event_summary timed default 1h matches exact spec: %r" % cal.add_event_summary("Dentist", "2026-12-15T15:00"))
    ok(cal.add_event_summary("Vacation", "2026-12-20") == "Add 'Vacation' on Sun Dec 20 (all day)",
       "add_event_summary all-day matches spec: %r" % cal.add_event_summary("Vacation", "2026-12-20"))
    ok(cal.add_event_summary("", "bad-date") == "Add an event to calendar",
       "add_event_summary handles bad input cleanly without raising")

    FAKE.calls.clear()

    def _add_handler(rec):
        b = rec["body"]
        return 200, {
            "id": "new-evt-1",
            "summary": b["summary"],
            "location": b.get("location", ""),
            "description": b.get("description", ""),
            "start": b["start"],
            "end": b["end"],
        }

    FAKE.handler = _add_handler
    res_add = cal.add_event("Dentist", "2026-12-15T15:00", location="Main St", notes="Private tooth note")
    ok(len(FAKE.calls) == 1 and FAKE.calls[0]["method"] == "POST"
       and FAKE.calls[0]["url"] == EVENTS_URL
       and FAKE.calls[0]["params"] == {"sendUpdates": "none"}
       and FAKE.calls[0]["scopes"] == [SCOPE_WRITE]
       and "attendees" not in FAKE.calls[0]["body"]
       and FAKE.calls[0]["body"]["start"] == {"dateTime": "2026-12-15T15:00:00-05:00"}
       and FAKE.calls[0]["body"]["end"] == {"dateTime": "2026-12-15T16:00:00-05:00"}
       and FAKE.calls[0]["body"]["description"] == "Private tooth note",
       "add_event sends POST with sendUpdates=none, NY offset, default +1h end, write scope, no attendees")
    ok(res_add["ok"] is True and res_add["event"]["id"] == "new-evt-1"
       and "Private tooth note" not in json.dumps(res_add)
       and res_add["log"]["note"] == "Added an event on Tue Dec 15."
       and res_add["log"]["details"] == "'Dentist' 3:00-4:00 PM, Main St",
       "add_event reply/log hide notes and format note/details cleanly: %s" % res_add["log"])

    # All-day add (end defaults to same day -> Google exclusive end is next day)
    FAKE.calls.clear()
    res_add_ad = cal.add_event("Vacation", "2026-12-20")
    ok(res_add_ad["ok"] is True
       and FAKE.calls[0]["body"]["start"] == {"date": "2026-12-20"}
       and FAKE.calls[0]["body"]["end"] == {"date": "2026-12-21"}
       and res_add_ad["log"]["note"] == "Added an event on Sun Dec 20."
       and res_add_ad["log"]["details"] == "'Vacation' all day",
       "add_event all-day uses date field with exclusive +1d Google end: %s" % FAKE.calls[0]["body"])

    # =========================================================================
    print("5. calendar_change_event: PATCH only given fields, repeating occurrence, summary & log")
    # =========================================================================
    EXISTING_EVENTS = {
        "ev-dentist": {
            "id": "ev-dentist",
            "summary": "Dentist",
            "location": "Main St",
            "start": {"dateTime": "2026-12-15T15:00:00-05:00"},
            "end": {"dateTime": "2026-12-15T16:00:00-05:00"},
        },
        "ev-rep_20261215": {
            "id": "ev-rep_20261215",
            "recurringEventId": "ev-rep",
            "summary": "Standup",
            "start": {"dateTime": "2026-12-15T09:00:00-05:00"},
            "end": {"dateTime": "2026-12-15T09:30:00-05:00"},
        },
    }

    def _event_crud_handler(rec):
        eid = rec["url"].rsplit("/", 1)[-1]
        if rec["method"] == "GET":
            if eid in EXISTING_EVENTS:
                return 200, dict(EXISTING_EVENTS[eid])
            return 404, {"error": {"code": 404, "message": "Not Found"}}
        if rec["method"] == "PATCH":
            if eid not in EXISTING_EVENTS:
                return 404, {"error": {"code": 404, "message": "Not Found"}}
            updated = dict(EXISTING_EVENTS[eid])
            updated.update(rec["body"])
            return 200, updated
        if rec["method"] == "DELETE":
            if eid not in EXISTING_EVENTS:
                return 404, {"error": {"code": 404, "message": "Not Found"}}
            return 204, None
        return 405, {}

    FAKE.handler = _event_crud_handler

    sum_move = cal.change_event_summary("ev-dentist", start="2026-12-16T10:00", end="2026-12-16T11:00")
    ok(sum_move == "Move 'Dentist' (Tue Dec 15) to Wed Dec 16, 10:00-11:00 AM",
       "change_event_summary move matches exact spec: %r" % sum_move)

    sum_rep = cal.change_event_summary("ev-rep_20261215", start="2026-12-16T10:00", end="2026-12-16T10:30")
    ok("this occurrence only" in sum_rep and "Standup" in sum_rep,
       "change_event_summary for repeating event says single occurrence: %r" % sum_rep)

    sum_bad_id = cal.change_event_summary("does-not-exist", title="Renamed")
    ok(isinstance(sum_bad_id, str) and bool(sum_bad_id) and "Renamed" in sum_bad_id,
       "change_event_summary with missing event still returns plain sentence without raising: %r" % sum_bad_id)

    # PATCH only location (no start/end/summary sent)
    FAKE.calls.clear()
    res_chg_loc = cal.change_event("ev-dentist", location="Oak Ave")
    patch_calls = [c for c in FAKE.calls if c["method"] == "PATCH"]
    ok(len(patch_calls) == 1
       and patch_calls[0]["url"] == EVENTS_URL + "/ev-dentist"
       and patch_calls[0]["params"] == {"sendUpdates": "none"}
       and patch_calls[0]["scopes"] == [SCOPE_WRITE]
       and patch_calls[0]["body"] == {"location": "Oak Ave"}
       and "attendees" not in patch_calls[0]["body"],
       "change_event PATCH sends only given fields with sendUpdates=none and no attendees: %s" % patch_calls)
    ok(res_chg_loc["ok"] is True and res_chg_loc["log"]["note"] == "Changed an event on Tue Dec 15."
       and "Main St" in res_chg_loc["log"]["details"] and "Oak Ave" in res_chg_loc["log"]["details"],
       "change_event log shows old to new: %s" % res_chg_loc["log"])

    # PATCH moving repeating occurrence
    FAKE.calls.clear()
    res_chg_rep = cal.change_event("ev-rep_20261215", start="2026-12-16T10:00", end="2026-12-16T10:30")
    ok(res_chg_rep["ok"] is True and res_chg_rep["single_occurrence"] is True
       and "this occurrence only" in res_chg_rep["log"]["details"]
       and res_chg_rep["log"]["note"] == "Changed an event on Wed Dec 16.",
       "change_event on repeating occurrence notes single occurrence: %s" % res_chg_rep["log"])

    # =========================================================================
    print("6. calendar_delete_event: summary, DELETE with sendUpdates=none, log, HARD_WORDS cap")
    # =========================================================================
    sum_del = cal.delete_event_summary("ev-dentist")
    ok(sum_del == "Delete 'Dentist' on Tue Dec 15, 3:00 PM",
       "delete_event_summary matches exact spec: %r" % sum_del)
    sum_del_miss = cal.delete_event_summary("does-not-exist")
    ok(sum_del_miss == "Delete a calendar event",
       "delete_event_summary on bad id returns plain sentence without raising: %r" % sum_del_miss)

    FAKE.calls.clear()
    res_del = cal.delete_event("ev-dentist")
    del_calls = [c for c in FAKE.calls if c["method"] == "DELETE"]
    ok(len(del_calls) == 1
       and del_calls[0]["url"] == EVENTS_URL + "/ev-dentist"
       and del_calls[0]["params"] == {"sendUpdates": "none"}
       and del_calls[0]["scopes"] == [SCOPE_WRITE],
       "delete_event sends DELETE with sendUpdates=none and write scope")
    ok(res_del["ok"] is True and res_del["deleted"] is True
       and res_del["log"]["note"] == "Deleted an event on Tue Dec 15."
       and res_del["log"]["details"] == "'Dentist' 3:00 PM",
       "delete_event log note and details match spec: %s" % res_del["log"])

    # HARD_WORDS read-only check: calendar_delete_event stays capped at mode 1 even if body.db has mode=2
    body_db = os.path.join(RIVIA_DIR, "body.db")
    bcon = sqlite3.connect(body_db)
    try:
        bcon.execute(
            "create table if not exists skill_modes("
            "skill text primary key, mode integer not null, set_at real not null, door text not null, note text)"
        )
        bcon.execute(
            "insert or replace into skill_modes values('tool:calendar_delete_event', 2, ?, 'app_button', 'test')",
            (time.time(),),
        )
        bcon.execute(
            "insert or replace into skill_modes values('tool:calendar_add_event', 2, ?, 'app_button', 'test')",
            (time.time(),),
        )
        bcon.commit()
    finally:
        bcon.close()
    ok(apps._tool_mode("calendar_delete_event") == 1 and apps._tool_mode("calendar_add_event") == 2,
       "calendar_delete_event is capped at mode 1 by HARD_WORDS while calendar_add_event is not")
    bcon = sqlite3.connect(body_db)
    try:
        bcon.execute("delete from skill_modes")
        bcon.commit()
    finally:
        bcon.close()

    # =========================================================================
    print("7. bad_input, not_found, calendar_http, and kit error pass-through")
    # =========================================================================
    bad_cases = [
        ("list bad start_date", cal.list_events("2026-13-99")),
        ("list bad end_date", cal.list_events("2026-12-12", "nope")),
        ("list end before start", cal.list_events("2026-12-15", "2026-12-12")),
        ("list range > 14 days", cal.list_events("2026-12-01", "2026-12-15")),
        ("free bad date", cal.find_free_time("not-a-date")),
        ("free end_hour <= start_hour", cal.find_free_time("2026-12-15", start_hour=18, end_hour=9)),
        ("free bad min_minutes", cal.find_free_time("2026-12-15", min_minutes=0)),
        ("add empty title", cal.add_event("   ", "2026-12-15T15:00")),
        ("add bad start", cal.add_event("Dentist", "tomorrow")),
        ("add end before start", cal.add_event("Dentist", "2026-12-15T15:00", "2026-12-15T14:00")),
        ("add all-day end before start", cal.add_event("Trip", "2026-12-15", "2026-12-14")),
        ("add mixed date and dt", cal.add_event("Mix", "2026-12-15", "2026-12-15T16:00")),
        ("change bad id", cal.change_event("../evil", title="X")),
        ("change no fields", cal.change_event("ev-dentist")),
        ("change bad end before start", cal.change_event("ev-dentist", start="2026-12-15T16:00", end="2026-12-15T15:00")),
        ("delete empty id", cal.delete_event("")),
    ]
    for label, rep in bad_cases:
        ok(rep.get("ok") is False and rep.get("code") == "bad_input" and bool(rep.get("msg")),
           "bad_input case (%s): %s" % (label, rep))

    # 404 -> not_found
    FAKE.handler = _event_crud_handler
    r_nf_chg = cal.change_event("missing-id", title="X")
    r_nf_del = cal.delete_event("missing-id")
    ok(r_nf_chg.get("ok") is False and r_nf_chg.get("code") == "not_found"
       and r_nf_del.get("ok") is False and r_nf_del.get("code") == "not_found",
       "Google 404 returns code='not_found'")

    # 500 -> calendar_http
    FAKE.handler = lambda rec: (500, {"error": {"message": "internal google raw error"}})
    r_500 = cal.list_events("2026-12-15")
    ok(r_500.get("ok") is False and r_500.get("code") == "calendar_http"
       and "internal google raw error" not in json.dumps(r_500),
       "non-2xx Google response returns code='calendar_http' without leaking raw Google JSON")

    # Kit errors pass through with their codes
    for code in ("calendar_login_expired", "calendar_token", "needs_google_permission"):
        FAKE.handler = lambda rec, c_=code: (0, {"ok": False, "code": c_, "scopes": [SCOPE_WRITE]})
        r_pass = cal.list_events("2026-12-15")
        ok(r_pass.get("ok") is False and r_pass.get("code") == code,
           "kit error %r passes through unchanged: %s" % (code, r_pass))

    # =========================================================================
    print("8. Wrapper path: locked by default, unlock, missing scope before Confirm, Confirm -> 1 insert, revoked scope on decide")
    # =========================================================================
    # Turn app.calendar ON in temp RIVIA_DIR: fresh install lists ONLY the 2 reads tools (acting tools locked)
    toggles.set_switch("app.calendar", True, door="app_button", note="calendar test")
    ok(set(reg.listed_names()) == {
        "check_myself", "my_tools", "my_recent_tool_use",
        "calendar_list_events", "calendar_find_free_time",
    }, "turning app.calendar ON on fresh install lists only built-ins + calendar reads tools: %s" % reg.listed_names())

    # Direct calls to locked acting tools return code 'locked' and make NO Google call
    write_fake_scopes([SCOPE_READ, SCOPE_DRIVE, SCOPE_WRITE])
    FAKE.handler = _add_handler
    FAKE.calls.clear()
    for act_name, act_kw in (
        ("calendar_add_event", {"title": "Dentist", "start": "2026-12-15T15:00"}),
        ("calendar_change_event", {"event_id": "ev-dentist", "title": "Moved"}),
        ("calendar_delete_event", {"event_id": "ev-dentist"}),
    ):
        act_entry = reg.entry_by_name(act_name)
        r_lk_direct = act_entry.fn(**act_kw)
        r_lk_guard = reg._wrap_entry_fn(act_entry, "app")(**act_kw)
        ok(r_lk_direct == {"ok": False, "code": "locked"}
           and r_lk_guard == {"ok": False, "code": "locked"}
           and len(FAKE.calls) == 0,
           "locked %s returns code='locked' with zero Google calls" % act_name)

    scr_locked = [a for a in apps.screen_view()["apps"] if a["name"] == "calendar"][0]
    scr_lk_map = {t["name"]: t for t in scr_locked["tools"]}
    ok(scr_lk_map["calendar_list_events"]["locked"] is False and scr_lk_map["calendar_list_events"]["mode"] == 1
       and scr_lk_map["calendar_add_event"]["locked"] is True and scr_lk_map["calendar_add_event"]["mode"] == 0
       and scr_lk_map["calendar_change_event"]["locked"] is True and scr_lk_map["calendar_change_event"]["mode"] == 0
       and scr_lk_map["calendar_delete_event"]["locked"] is True and scr_lk_map["calendar_delete_event"]["mode"] == 0,
       "screen_view reports locked calendar acting tools with locked=True and mode=0")

    # Unlock the 3 acting tools via app_button (as POST /phone/v1/settings/apps does after a level-up)
    for act_name in ("calendar_add_event", "calendar_change_event", "calendar_delete_event"):
        apps_settings.set_unlocked("calendar", act_name, True, door="app_button", note="calendar test unlock")
    ok("calendar_add_event" in reg.listed_names() and len(reg.listed_names()) == 8,
       "unlocking calendar acting tools lists all 5 calendar tools alongside the 3 built-ins")

    add_entry = reg.entry_by_name("calendar_add_event")
    add_wrapped = add_entry.fn
    FAKE.handler = _add_handler

    # 8a. Missing write scope (token only has read + drive): mode 1 returns needs_google_permission, NO pending row, NO write
    write_fake_scopes([SCOPE_READ, SCOPE_DRIVE])
    FAKE.calls.clear()
    pnd_before = len(apps.list_pending())
    r_miss = add_wrapped(title="Dentist", start="2026-12-15T15:00", location="Main St")
    ok(r_miss == {
        "ok": True,
        "status": "needs_google_permission",
        "app": "calendar",
        "scopes": [SCOPE_WRITE],
        "say": apps.GOOGLE_PERM_SAY,
    } and len(apps.list_pending()) == pnd_before and len(FAKE.calls) == 0,
       "missing write scope at mode 1 returns status='needs_google_permission', creates NO pending row, makes NO write")

    # 8b. Grant write scope: mode 1 returns needs_confirm and makes NO write call
    write_fake_scopes([SCOPE_READ, SCOPE_DRIVE, SCOPE_WRITE])
    FAKE.calls.clear()
    r_conf = add_wrapped(title="Dentist", start="2026-12-15T15:00", location="Main St")
    ok(r_conf.get("ok") is True and r_conf.get("status") == "needs_confirm"
       and isinstance(r_conf.get("confirm_id"), str) and len(r_conf["confirm_id"]) == 16
       and r_conf.get("summary") == "Add 'Dentist' on Tue Dec 15, 3:00-4:00 PM (Main St)"
       and len(FAKE.calls) == 0,
       "calendar_add_event at mode 1 returns needs_confirm and makes no write call: %s" % r_conf)

    # 8c. Confirming through rivia_apps.decide_pending makes EXACTLY ONE insert call
    st_cf, rep_cf = apps.decide_pending(r_conf["confirm_id"], "confirm", door="app_button")
    ok(st_cf == 200 and rep_cf.get("ok") is True and rep_cf.get("state") == "confirmed"
       and len(FAKE.calls) == 1 and FAKE.calls[0]["method"] == "POST"
       and FAKE.calls[0]["url"] == EVENTS_URL
       and FAKE.calls[0]["params"] == {"sendUpdates": "none"},
       "confirming through rivia_apps.decide_pending makes exactly one insert call: %s" % rep_cf)

    # 8d. Revoked write scope between Confirm creation and decide_pending returns status + scopes and makes NO write
    FAKE.calls.clear()
    r_conf2 = add_wrapped(title="Follow-up", start="2026-12-16T10:00")
    ok(r_conf2.get("status") == "needs_confirm", "queued second pending add while scope granted")
    write_fake_scopes([SCOPE_READ, SCOPE_DRIVE])
    st_rev, rep_rev = apps.decide_pending(r_conf2["confirm_id"], "confirm", door="app_button")
    ok(st_rev == 200 and rep_rev.get("ok") is True and rep_rev.get("state") == "failed"
       and rep_rev.get("status") == "needs_google_permission"
       and rep_rev.get("scopes") == [SCOPE_WRITE]
       and len(FAKE.calls) == 0,
       "decide_pending hitting missing write scope returns status + scopes and makes no write: %s" % rep_rev)

    # 8d2. Locking calendar_add_event after Confirm creation refuses decide_pending (409 locked), expires row, no Google call
    write_fake_scopes([SCOPE_READ, SCOPE_DRIVE, SCOPE_WRITE])
    FAKE.calls.clear()
    r_conf_lk = add_wrapped(title="Before-Lock", start="2026-12-16T11:00")
    ok(r_conf_lk.get("status") == "needs_confirm", "queued pending add before locking")
    apps_settings.set_unlocked("calendar", "calendar_add_event", False, door="app_button", note="lock again")
    st_lk_dec, rep_lk_dec = apps.decide_pending(r_conf_lk["confirm_id"], "confirm", door="app_button")
    ok(st_lk_dec == 409 and rep_lk_dec.get("ok") is False and rep_lk_dec.get("code") == "locked"
       and len(FAKE.calls) == 0,
       "decide_pending on now-locked calendar_add_event returns 409 locked with zero Google calls: %s" % rep_lk_dec)
    apps_settings.set_unlocked("calendar", "calendar_add_event", True, door="app_button", note="re-unlock for 8e/9i")

    # 8e. Wrapper path for calendar_change_event and calendar_delete_event: summary_fn reads event with _CURRENT_APP set
    write_fake_scopes([SCOPE_READ, SCOPE_DRIVE, SCOPE_WRITE])
    FAKE.handler = _event_crud_handler
    chg_wrapped = reg.entry_by_name("calendar_change_event").fn
    del_wrapped = reg.entry_by_name("calendar_delete_event").fn
    FAKE.calls.clear()
    r_chg_cf = chg_wrapped(event_id="ev-dentist", start="2026-12-16T10:00", end="2026-12-16T11:00")
    ok(r_chg_cf.get("status") == "needs_confirm"
       and r_chg_cf.get("summary") == "Move 'Dentist' (Tue Dec 15) to Wed Dec 16, 10:00-11:00 AM"
       and all(c["method"] == "GET" for c in FAKE.calls),
       "change_event wrapper reads event for Confirm summary and makes no write before Confirm: %s" % r_chg_cf)
    st_chg_ok, rep_chg_ok = apps.decide_pending(r_chg_cf["confirm_id"], "confirm", door="app_button")
    ok(st_chg_ok == 200 and rep_chg_ok.get("state") == "confirmed"
       and sum(1 for c in FAKE.calls if c["method"] == "PATCH") == 1,
       "confirming change_event makes exactly one PATCH call: %s" % rep_chg_ok)

    FAKE.calls.clear()
    r_del_cf = del_wrapped(event_id="ev-dentist")
    ok(r_del_cf.get("status") == "needs_confirm"
       and r_del_cf.get("summary") == "Delete 'Dentist' on Tue Dec 15, 3:00 PM"
       and all(c["method"] == "GET" for c in FAKE.calls),
       "delete_event wrapper reads event for Confirm summary and makes no DELETE before Confirm: %s" % r_del_cf)
    st_del_ok, rep_del_ok = apps.decide_pending(r_del_cf["confirm_id"], "confirm", door="app_button")
    ok(st_del_ok == 200 and rep_del_ok.get("state") == "confirmed"
       and sum(1 for c in FAKE.calls if c["method"] == "DELETE") == 1,
       "confirming delete_event makes exactly one DELETE call: %s" % rep_del_ok)

    # 8f. Reading tool wrapper with missing read scope returns needs_google_permission without calling Google
    list_wrapped = reg.entry_by_name("calendar_list_events").fn
    write_fake_scopes([SCOPE_DRIVE])
    FAKE.calls.clear()
    r_read_miss = list_wrapped(start_date="2026-12-15")
    ok(r_read_miss == {
        "ok": True,
        "status": "needs_google_permission",
        "app": "calendar",
        "scopes": [SCOPE_READ],
        "say": apps.GOOGLE_PERM_SAY,
    } and len(FAKE.calls) == 0,
       "list_events wrapper returns needs_google_permission when read scope missing: %s" % r_read_miss)

    # 8g. 100-event cap in list_events and all-busy day in find_free_time
    FAKE.handler = lambda rec: (
        200,
        {
            "items": [
                {
                    "id": "e-%d" % i,
                    "summary": "Item %d" % i,
                    "start": {"dateTime": "2026-12-15T09:00:00-05:00"},
                    "end": {"dateTime": "2026-12-15T09:15:00-05:00"},
                }
                for i in range(115)
            ]
        },
    )
    r_cap = cal.list_events("2026-12-15")
    ok(r_cap["ok"] is True and r_cap["count"] == 100 and len(r_cap["events"]) == 100,
       "list_events caps normalized events at 100")

    FAKE.handler = lambda rec: (
        200,
        {
            "items": [
                {
                    "id": "e-full",
                    "summary": "All Day Work",
                    "start": {"dateTime": "2026-12-15T08:00:00-05:00"},
                    "end": {"dateTime": "2026-12-15T19:00:00-05:00"},
                }
            ]
        },
    )
    r_busy = cal.find_free_time("2026-12-15")
    ok(r_busy["ok"] is True and r_busy["free"] == [] and "No free gaps" in r_busy["log"]["details"],
       "find_free_time reports empty list and plain details when fully booked: %s" % r_busy["log"])

    # =========================================================================
    print("9. Round 2: type-switching PATCH, time budget values, free-time exclusions, id encoding, 500 on write, all-day/time-only")
    # =========================================================================
    # The tests below call the module functions directly, so the Confirm mode doesn't matter; make the wrapper run too.
    CRUD2 = {
        "ev-timed": {
            "id": "ev-timed", "summary": "Dentist",
            "start": {"dateTime": "2026-12-15T15:00:00-05:00"}, "end": {"dateTime": "2026-12-15T16:00:00-05:00"},
        },
        "ev-day": {
            "id": "ev-day", "summary": "Trip",
            "start": {"date": "2026-12-15"}, "end": {"date": "2026-12-17"},
        },
    }

    def _crud2(rec):
        eid = urllib.parse.unquote(rec["url"].rsplit("/", 1)[-1])
        if rec["method"] == "GET":
            return (200, dict(CRUD2[eid])) if eid in CRUD2 else (404, {})
        if rec["method"] == "PATCH":
            upd = dict(CRUD2[eid])
            upd.update({k: v for k, v in rec["body"].items()})
            # emulate Google: null removes the key
            for k in ("start", "end"):
                if k in upd and isinstance(upd[k], dict):
                    upd[k] = {kk: vv for kk, vv in upd[k].items() if vv is not None}
            return 200, upd
        return 204, None

    FAKE.handler = _crud2

    # 9a. timed -> all-day: the dateTime key goes out as null
    FAKE.calls.clear()
    r_t2d = cal.change_event("ev-timed", start="2026-12-16", end="2026-12-17")
    p_t2d = [c for c in FAKE.calls if c["method"] == "PATCH"][0]["body"]
    ok(p_t2d["start"] == {"date": "2026-12-16", "dateTime": None}
       and p_t2d["end"] == {"date": "2026-12-18", "dateTime": None}
       and r_t2d["ok"] is True and r_t2d["event"]["all_day"] is True,
       "timed -> all-day PATCH carries dateTime: null on start and end: %s" % p_t2d)

    # 9b. all-day -> timed: the date key goes out as null
    FAKE.calls.clear()
    r_d2t = cal.change_event("ev-day", start="2026-12-16T10:00", end="2026-12-16T11:00")
    p_d2t = [c for c in FAKE.calls if c["method"] == "PATCH"][0]["body"]
    ok(p_d2t["start"] == {"dateTime": "2026-12-16T10:00:00-05:00", "date": None}
       and p_d2t["end"] == {"dateTime": "2026-12-16T11:00:00-05:00", "date": None}
       and r_d2t["ok"] is True and r_d2t["event"]["all_day"] is False,
       "all-day -> timed PATCH carries date: null on start and end: %s" % p_d2t)

    # 9c. start-only switch, both directions
    FAKE.calls.clear()
    cal.change_event("ev-timed", start="2026-12-16")
    p_t2d_s = [c for c in FAKE.calls if c["method"] == "PATCH"][0]["body"]
    FAKE.calls.clear()
    cal.change_event("ev-day", start="2026-12-16T09:00")
    p_d2t_s = [c for c in FAKE.calls if c["method"] == "PATCH"][0]["body"]
    ok(p_t2d_s["start"].get("dateTime", 1) is None and p_t2d_s["end"].get("dateTime", 1) is None
       and p_d2t_s["start"].get("date", 1) is None and p_d2t_s["end"].get("date", 1) is None,
       "start-only type switch also sends the other key as null (both directions)")

    # 9d. same-type edits send no null keys: time-only PATCH and all-day PATCH
    FAKE.calls.clear()
    cal.change_event("ev-timed", start="2026-12-16T10:00")
    p_time = [c for c in FAKE.calls if c["method"] == "PATCH"][0]["body"]
    FAKE.calls.clear()
    cal.change_event("ev-day", start="2026-12-20", end="2026-12-21")
    p_allday = [c for c in FAKE.calls if c["method"] == "PATCH"][0]["body"]
    ok(p_time == {"start": {"dateTime": "2026-12-16T10:00:00-05:00"}, "end": {"dateTime": "2026-12-16T11:00:00-05:00"}},
       "time-only PATCH keeps the 1h duration and sends no null keys: %s" % p_time)
    ok(p_allday == {"start": {"date": "2026-12-20"}, "end": {"date": "2026-12-22"}},
       "all-day PATCH sends date keys only (end inclusive -> exclusive): %s" % p_allday)

    # 9e. time budget: GET 8 s, PATCH/DELETE 11 s (pair stays under the declared 20 s)
    FAKE.calls.clear()
    cal.change_event("ev-timed", title="Dentist 2")
    cal.delete_event("ev-timed")
    tb = [(c["method"], c["timeout_s"]) for c in FAKE.calls]
    ok(tb == [("GET", 8), ("PATCH", 11), ("GET", 8), ("DELETE", 11)] and 8 + 11 < 20,
       "change/delete pass timeout_s=8 for the GET and 11 for the write: %s" % tb)

    # 9g. find_free_time ignores transparent events and events Jordan declined; others still block
    def _free_handler(rec):
        return 200, {"items": [
            {"id": "t", "summary": "FYI block", "transparency": "transparent",
             "start": {"dateTime": "2026-12-15T09:00:00-05:00"}, "end": {"dateTime": "2026-12-15T12:00:00-05:00"}},
            {"id": "d", "summary": "Declined meeting",
             "attendees": [{"email": "a@example.com"}, {"email": "me@example.com", "self": True, "responseStatus": "declined"}],
             "start": {"dateTime": "2026-12-15T12:00:00-05:00"}, "end": {"dateTime": "2026-12-15T14:00:00-05:00"}},
            {"id": "o", "summary": "Other declined (not me)",
             "attendees": [{"email": "a@example.com", "responseStatus": "declined"},
                           {"email": "me@example.com", "self": True, "responseStatus": "accepted"}],
             "start": {"dateTime": "2026-12-15T14:00:00-05:00"}, "end": {"dateTime": "2026-12-15T15:00:00-05:00"}},
        ]}

    FAKE.handler = _free_handler
    r_free = cal.find_free_time("2026-12-15", start_hour=9, end_hour=18, min_minutes=30)
    ok(r_free["ok"] is True
       and r_free["free"] == [{"start": "09:00", "end": "14:00", "minutes": 300},
                              {"start": "15:00", "end": "18:00", "minutes": 180}],
       "transparent and self-declined events don't block time; accepted ones do: %s" % r_free["free"])
    FAKE.handler = lambda rec: (200, {"items": [
        {"id": "t", "summary": "FYI", "transparency": "transparent",
         "start": {"dateTime": "2026-12-15T09:00:00-05:00"}, "end": {"dateTime": "2026-12-15T18:00:00-05:00"}}]})
    r_free_t = cal.find_free_time("2026-12-15")
    FAKE.handler = lambda rec: (200, {"items": [
        {"id": "d", "summary": "Declined", "attendees": [{"self": True, "responseStatus": "declined"}],
         "start": {"dateTime": "2026-12-15T09:00:00-05:00"}, "end": {"dateTime": "2026-12-15T18:00:00-05:00"}}]})
    r_free_d = cal.find_free_time("2026-12-15")
    ok(r_free_t["free"] == [{"start": "09:00", "end": "18:00", "minutes": 540}]
       and r_free_d["free"] == [{"start": "09:00", "end": "18:00", "minutes": 540}],
       "a transparent-only day and a self-declined-only day both stay fully free")
    # list_events still shows them (only free-time ignores them)
    r_list_t = cal.list_events("2026-12-15")
    ok(r_list_t["ok"] is True and r_list_t["count"] == 1, "list_events still lists a self-declined event")

    # 9h. event ids with ?, % and # are percent-encoded in the URL path (no query or fragment is smuggled in)
    FAKE.handler = lambda rec: (404, {}) if rec["method"] == "GET" else (204, None)
    for eid in ("a?b", "a%b", "a#b", "x?y=1#z%41"):
        FAKE.calls.clear()
        cal.change_event(eid, title="X")
        cal.delete_event(eid)
        urls = [c["url"] for c in FAKE.calls]
        enc = urllib.parse.quote(eid, safe="")
        ok(urls and all(u == EVENTS_URL + "/" + enc for u in urls)
           and all("?" not in u and "#" not in u and u.count("%") >= 1 for u in urls)
           and all(c["params"] in (None, {"sendUpdates": "none"}) for c in FAKE.calls),
           "event id %r is percent-encoded in the URL path and no query is changed: %s" % (eid, urls))

    # 9i. a 500 on a write gives calendar_http and comes through the wrapper unchanged
    def _write_500(rec):
        if rec["method"] == "GET":
            return 200, dict(CRUD2["ev-timed"])
        return 500, {"error": {"message": "secret raw google failure"}}

    FAKE.handler = _write_500
    for label, fn_call in (
        ("add", lambda: cal.add_event("Dentist", "2026-12-15T15:00")),
        ("change", lambda: cal.change_event("ev-timed", title="Z")),
        ("delete", lambda: cal.delete_event("ev-timed")),
    ):
        r500 = fn_call()
        ok(r500.get("ok") is False and r500.get("code") == "calendar_http"
           and "secret raw google failure" not in json.dumps(r500),
           "500 on %s write gives code calendar_http without raw Google text: %s" % (label, r500))
    write_fake_scopes([SCOPE_READ, SCOPE_WRITE])
    orig_tool_mode = apps._tool_mode
    apps._tool_mode = lambda name: 2   # skip Confirm so the wrapper runs the tool directly (test-only)
    try:
        FAKE.calls.clear()
        r_wrap500 = reg.entry_by_name("calendar_add_event").fn(title="Dentist", start="2026-12-15T15:00")
    finally:
        apps._tool_mode = orig_tool_mode
    ok(r_wrap500.get("ok") is False and r_wrap500.get("code") == "calendar_http"
       and "status" not in r_wrap500 and "log" not in r_wrap500
       and [c["method"] for c in FAKE.calls] == ["POST"],
       "500 on a write through the wrapper (mode 2) comes through unchanged as calendar_http: %s" % r_wrap500)

    # 9j. manifest descriptions say all-day end is inclusive
    descr = {t["name"]: t["description"] for t in manifest_raw["tools"]}
    ok("last day, inclusive" in descr["calendar_add_event"] and "last day, inclusive" in descr["calendar_change_event"],
       "add/change tool descriptions say that for all-day events end is the last day, inclusive")


finally:
    kit.google_request = ORIG_GOOGLE_REQUEST

print("\n%d checks, %d failed" % (CHECKS, FAILED))
sys.exit(1 if FAILED else 0)
