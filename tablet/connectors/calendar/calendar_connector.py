"""Calendar connector: read Main, Rivia, and US Holidays calendars, find free time, add, change or delete events,
and set, list or delete reminders on a separate Rivia Reminders calendar."""
import json
import os
import re
import time
import urllib.parse
from datetime import date as Date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import rivia_appkit as kit

CONNECTOR_NAME = "calendar"
TZ = ZoneInfo("America/New_York")
SCOPE_READ = "https://www.googleapis.com/auth/calendar.events.readonly"
SCOPE_WRITE = "https://www.googleapis.com/auth/calendar.events.owned"
CALENDARS_URL = "https://www.googleapis.com/calendar/v3/calendars"
EVENTS_URL = "https://www.googleapis.com/calendar/v3/calendars/primary/events"
CALENDARS_CONFIG_FILE = "calendars.json"
RIVIA_CAL_SUFFIX = "@group.calendar.google.com"
_BUILTIN_MAIN = {"id": "primary", "label": "Main", "write": True, "free_time": True}
_BUILTIN_HOLIDAYS = {
    "id": "en.usa#holiday@group.v.calendar.google.com",
    "label": "US Holidays",
    "write": False,
    "free_time": False,
}
MAX_DAYS = 14
MAX_EVENTS = 100
REMINDERS_KEY = "reminders"
REMINDERS_DEFAULT_LABEL = "Rivia Reminders"
REMINDER_MAX_TITLE = 200
REMINDER_MAX_DAYS = 366
REMINDER_MINUTES = 15            # a reminder is a 15-minute timed event; Google's popup fires at its start
REMINDER_LIST_TIMEOUT_S = 6
REMINDER_MASTER_TIMEOUT_S = 2    # GET of a recurring event's series to read its RRULE
REMINDER_MAX_PAGES = 10          # list pages per call, so a looping next page can't run on
REMINDER_LIST_BUDGET_S = 14      # stop paging / reading series after this, under the tool's 20 s budget
_REPEAT_FREQ = {"daily": "DAILY", "weekly": "WEEKLY", "monthly": "MONTHLY", "yearly": "YEARLY"}
LIST_TIMEOUT_S = 6     # multi-calendar list/free-time reads: 6 s per call keeps the 15 s budget
GET_TIMEOUT_S = 8      # change/delete make two Google calls (GET then write): 8 s + 11 s stays under 20 s
WRITE_TIMEOUT_S = 11

_DATE_PAT = r"^\d{4}-\d{2}-\d{2}$"
_DT_PAT = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?$"


def _fail(code: str, msg: str) -> dict:
    rep = kit.fail(code, msg)
    rep["msg"] = rep["error"]["msg"]
    return rep


def _parse_date(raw) -> Date | None:
    if not isinstance(raw, str):
        return None
    s = raw.strip()
    if not re.match(_DATE_PAT, s):
        return None
    try:
        return Date.fromisoformat(s)
    except ValueError:
        return None


def _parse_when(raw) -> tuple[str, Date | datetime] | None:
    """Parse 'YYYY-MM-DD' as ('date', Date) or 'YYYY-MM-DDTHH:MM[:SS]' as ('dt', aware NY datetime)."""
    if not isinstance(raw, str):
        return None
    s = raw.strip()
    if re.match(_DATE_PAT, s):
        try:
            return "date", Date.fromisoformat(s)
        except ValueError:
            return None
    if re.match(_DT_PAT, s):
        try:
            return "dt", datetime.fromisoformat(s).replace(tzinfo=TZ)
        except ValueError:
            return None
    return None


def _parse_rfc3339(raw: str) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    s = raw.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=TZ)
    return dt.astimezone(TZ)


def _clean_event_id(raw) -> str | None:
    if not isinstance(raw, str):
        return None
    eid = raw.strip()
    if not eid or "/" in eid or "\\" in eid or ".." in eid:
        return None
    if any(ch.isspace() or ord(ch) < 32 for ch in eid):
        return None
    return eid


def _valid_rivia_cal_id(raw) -> str | None:
    if not isinstance(raw, str):
        return None
    cid = raw.strip()
    if not cid or not cid.endswith(RIVIA_CAL_SUFFIX) or len(cid) <= len(RIVIA_CAL_SUFFIX):
        return None
    if any(ch in cid for ch in ("/", "?", "#", "\\")):
        return None
    if any(ch.isspace() or ord(ch) < 32 for ch in cid):
        return None
    return cid


def _load_cal_entry(key: str, default_label: str) -> dict | None:
    """Read one calendar entry ({id, label}) from calendars.json; None when missing, broken or the id is invalid."""
    try:
        cfg_path = os.path.join(kit.connector_dir(CONNECTOR_NAME), CALENDARS_CONFIG_FILE)
        if not os.path.isfile(cfg_path):
            return None
        with open(cfg_path, encoding="utf-8") as fh:
            raw = json.load(fh)
    except (OSError, ValueError, TypeError):
        return None
    if not isinstance(raw, dict):
        return None
    entry = raw.get(key)
    if not isinstance(entry, dict):
        return None
    cid = _valid_rivia_cal_id(entry.get("id"))
    if cid is None:
        return None
    if key == REMINDERS_KEY:
        rivia = raw.get("rivia")
        rivia_id = _valid_rivia_cal_id(rivia.get("id")) if isinstance(rivia, dict) else None
        if rivia_id is not None and cid.lower() == rivia_id.lower():
            return None
    raw_label = entry.get("label")
    label = raw_label.strip() if isinstance(raw_label, str) and raw_label.strip() else default_label
    return {"id": cid, "label": label}


def _load_rivia_calendar() -> dict | None:
    entry = _load_cal_entry("rivia", "Rivia")
    if entry is None:
        return None
    return {"id": entry["id"], "label": entry["label"], "write": True, "free_time": True}


def _load_reminders_calendar() -> dict | None:
    """The separate Rivia Reminders calendar. Only the reminder tools use it; _calendars() never offers it."""
    return _load_cal_entry(REMINDERS_KEY, REMINDERS_DEFAULT_LABEL)


def _calendars() -> dict[str, dict]:
    cals: dict[str, dict] = {"main": dict(_BUILTIN_MAIN)}
    rivia_cal = _load_rivia_calendar()
    if rivia_cal is not None:
        cals["rivia"] = rivia_cal
    cals["holidays"] = dict(_BUILTIN_HOLIDAYS)
    return cals


def _events_url(cal_id: str) -> str:
    return "%s/%s/events" % (CALENDARS_URL, urllib.parse.quote(cal_id, safe=""))


def _event_url(cal_id: str, event_id: str) -> str:
    return "%s/%s" % (_events_url(cal_id), urllib.parse.quote(event_id, safe=""))


def _resolve_list_calendars(calendar: str) -> tuple[list[tuple[str, dict]] | None, str | None, dict | None]:
    cals = _calendars()
    if not isinstance(calendar, str):
        allowed = ", ".join(["all"] + list(cals.keys()))
        return None, None, _fail("bad_input", "calendar must be one of: %s." % allowed)
    key = calendar.strip().lower()
    if key == "all":
        return list(cals.items()), "all", None
    if key in cals:
        return [(key, cals[key])], key, None
    allowed = ", ".join(["all"] + list(cals.keys()))
    return None, None, _fail("bad_input", "Unknown calendar %r. Choose from: %s." % (calendar, allowed))


def _resolve_write_calendar(calendar: str, action: str = "add to") -> tuple[str | None, dict | None, dict | None]:
    cals = _calendars()
    if not isinstance(calendar, str) or not calendar.strip():
        return None, None, _fail("bad_input", "She can't %s that calendar." % action)
    key = calendar.strip().lower()
    if key in cals:
        cal_cfg = cals[key]
        if cal_cfg.get("write"):
            return key, cal_cfg, None
        return None, None, _fail("bad_input", "She can't %s %s." % (action, cal_cfg["label"]))
    label = "Rivia" if key == "rivia" else calendar.strip()
    return None, None, _fail("bad_input", "She can't %s %s." % (action, label))


def _cal_label_for_summary(calendar: str) -> str:
    cals = _calendars()
    if isinstance(calendar, str) and calendar.strip():
        key = calendar.strip().lower()
        if key in cals:
            return cals[key]["label"]
        if key == "rivia":
            return "Rivia"
        return calendar.strip()
    return cals["main"]["label"]


def _fmt_day(d: Date) -> str:
    return "%s %s %d" % (d.strftime("%a"), d.strftime("%b"), d.day)


def _fmt_day_range(d1: Date, d2: Date) -> str:
    if d1 == d2:
        return _fmt_day(d1)
    if d1.year == d2.year and d1.month == d2.month:
        return "%s %d-%d" % (d1.strftime("%b"), d1.day, d2.day)
    return "%s %d-%s %d" % (d1.strftime("%b"), d1.day, d2.strftime("%b"), d2.day)


def _fmt_time(dt: datetime) -> str:
    local = dt.astimezone(TZ)
    h12 = local.hour % 12 or 12
    ampm = "AM" if local.hour < 12 else "PM"
    return "%d:%02d %s" % (h12, local.minute, ampm)


def _fmt_time_range(dt_start: datetime, dt_end: datetime) -> str:
    s = dt_start.astimezone(TZ)
    e = dt_end.astimezone(TZ)
    if s.date() == e.date():
        ampm_s = "AM" if s.hour < 12 else "PM"
        ampm_e = "AM" if e.hour < 12 else "PM"
        if ampm_s == ampm_e:
            h1 = s.hour % 12 or 12
            h2 = e.hour % 12 or 12
            return "%d:%02d-%d:%02d %s" % (h1, s.minute, h2, e.minute, ampm_s)
        return "%s-%s" % (_fmt_time(s), _fmt_time(e))
    return "%s %s - %s %s" % (_fmt_day(s.date()), _fmt_time(s), _fmt_day(e.date()), _fmt_time(e))


def _norm_event(item) -> dict | None:
    """Normalize a Google Calendar event to {id, title, start, end, all_day, location}. None if cancelled/unusable."""
    if not isinstance(item, dict):
        return None
    if (item.get("status") or "").lower() == "cancelled":
        return None
    start = item.get("start") or {}
    end = item.get("end") or {}
    if not isinstance(start, dict) or not isinstance(end, dict):
        return None
    eid = str(item.get("id") or "")
    title = str(item.get("summary") or item.get("title") or "")
    location = str(item.get("location") or "")
    if "date" in start and "dateTime" not in start:
        s_date = start.get("date")
        if not isinstance(s_date, str) or not s_date.strip():
            return None
        e_date = end.get("date")
        if not isinstance(e_date, str) or not e_date.strip():
            e_date = s_date
        return {
            "id": eid,
            "title": title,
            "start": s_date,
            "end": e_date,
            "all_day": True,
            "location": location,
        }
    dt_s = start.get("dateTime")
    dt_e = end.get("dateTime")
    if not isinstance(dt_s, str) or not dt_s or not isinstance(dt_e, str) or not dt_e:
        return None
    return {
        "id": eid,
        "title": title,
        "start": dt_s,
        "end": dt_e,
        "all_day": False,
        "location": location,
    }


def _all_day_inclusive_end(start_d: Date, gcal_end_d: Date | None) -> Date:
    """Convert Google's exclusive all-day end date back to an inclusive end date."""
    if gcal_end_d is None or gcal_end_d <= start_d:
        return start_d
    return gcal_end_d - timedelta(days=1)


def _event_day(ev: dict) -> Date:
    if ev.get("all_day"):
        d = _parse_date(ev.get("start"))
        if d is not None:
            return d
    else:
        dt = _parse_rfc3339(ev.get("start") or "")
        if dt is not None:
            return dt.date()
    return _parse_date(kit.today()) or kit.now().date()


def _event_day_label(ev: dict) -> str:
    return _fmt_day(_event_day(ev))


def _event_start_time_label(ev: dict) -> str:
    if ev.get("all_day"):
        return "all day"
    dt = _parse_rfc3339(ev.get("start") or "")
    return _fmt_time(dt) if dt is not None else ""


def _event_when_label(ev: dict) -> str:
    if ev.get("all_day"):
        d1 = _parse_date(ev.get("start"))
        d2_raw = _parse_date(ev.get("end"))
        if d1 is not None:
            d2 = _all_day_inclusive_end(d1, d2_raw)
            if d2 == d1:
                return "%s (all day)" % _fmt_day(d1)
            return "%s (all day)" % _fmt_day_range(d1, d2)
        return "all day"
    s = _parse_rfc3339(ev.get("start") or "")
    e = _parse_rfc3339(ev.get("end") or "")
    if s is not None and e is not None:
        if s.date() == e.date():
            return "%s, %s" % (_fmt_day(s.date()), _fmt_time_range(s, e))
        return _fmt_time_range(s, e)
    if s is not None:
        return "%s, %s" % (_fmt_day(s.date()), _fmt_time(s))
    return ""


def _event_brief(ev: dict) -> str:
    title = ev.get("title") or "Untitled event"
    when = _event_when_label(ev)
    loc = (ev.get("location") or "").strip()
    base = "'%s' %s" % (title, when) if when else "'%s'" % title
    if loc:
        return "%s, %s" % (base, loc)
    return base


def _check_google_response(status: int, data, *, for_event: bool = False) -> dict | None:
    """Return an error dict if a Google call failed, else None."""
    if status == 0:
        if isinstance(data, dict) and data.get("ok") is False:
            return data
        return _fail("calendar_http", "Google Calendar request failed.")
    if status == 401 and isinstance(data, dict) and data.get("ok") is False and data.get("code"):
        return data
    if status == 404 and for_event:
        return _fail("not_found", "Event not found.")
    if not (200 <= status < 300):
        return _fail("calendar_http", "Google Calendar returned HTTP %d." % status)
    return None


def _is_from_others(item, cal_key: str) -> bool:
    """True when a raw Google event may carry outside text (invitation from others or has attendees).

    Holidays-calendar events count as his own (public, read-only, no invitations).
    For Main and Rivia, treat an event as from_others whenever Google's creator.self or
    organizer.self isn't true, or the event has attendees.
    """
    if cal_key == "holidays":
        # Holidays-calendar events count as his own (public, read-only, no invitations).
        return False
    if not isinstance(item, dict):
        return True
    creator = item.get("creator")
    organizer = item.get("organizer")
    creator_self = isinstance(creator, dict) and creator.get("self") is True
    organizer_self = isinstance(organizer, dict) and organizer.get("self") is True
    attendees = item.get("attendees")
    has_attendees = isinstance(attendees, list) and len(attendees) > 0
    return (not creator_self) or (not organizer_self) or has_attendees


def _is_free_item(item) -> bool:
    """True when a raw Google event should not block time: marked transparent, or Jordan declined it."""
    if not isinstance(item, dict):
        return False
    if str(item.get("transparency") or "").lower() == "transparent":
        return True
    attendees = item.get("attendees")
    if isinstance(attendees, list):
        for a in attendees:
            if isinstance(a, dict) and a.get("self") is True and str(a.get("responseStatus") or "").lower() == "declined":
                return True
    return False


def _event_sort_key(ev: dict) -> tuple[datetime, int, str]:
    if ev.get("all_day"):
        d = _parse_date(ev.get("start"))
        if d is not None:
            return datetime(d.year, d.month, d.day, 0, 0, 0, tzinfo=TZ), 0, str(ev.get("title") or "")
    else:
        dt = _parse_rfc3339(ev.get("start") or "")
        if dt is not None:
            return dt.astimezone(TZ), 1, str(ev.get("title") or "")
    return datetime.max.replace(tzinfo=TZ), 2, str(ev.get("start") or "")


def _fetch_events_window(
    cal_key: str,
    cal_cfg: dict,
    d1: Date,
    d2: Date,
    *,
    skip_free: bool = False,
) -> tuple[list[dict] | None, dict | None]:
    time_min = datetime(d1.year, d1.month, d1.day, 0, 0, 0, tzinfo=TZ).isoformat()
    d_next = d2 + timedelta(days=1)
    time_max = datetime(d_next.year, d_next.month, d_next.day, 0, 0, 0, tzinfo=TZ).isoformat()
    status, data = kit.google_request(
        CONNECTOR_NAME,
        "GET",
        _events_url(cal_cfg["id"]),
        params={
            "timeMin": time_min,
            "timeMax": time_max,
            "singleEvents": "true",
            "orderBy": "startTime",
            "maxResults": str(MAX_EVENTS),
        },
        scopes=[SCOPE_READ],
        timeout_s=LIST_TIMEOUT_S,
    )
    err = _check_google_response(status, data, for_event=False)
    if err is not None:
        return None, err
    items = data.get("items") if isinstance(data, dict) else []
    if not isinstance(items, list):
        items = []
    events: list[dict] = []
    for item in items:
        if skip_free and _is_free_item(item):
            continue
        ev = _norm_event(item)
        if ev is not None:
            ev["calendar"] = cal_key
            ev["calendar_label"] = cal_cfg["label"]
            ev["from_others"] = _is_from_others(item, cal_key)
            events.append(ev)
            if len(events) >= MAX_EVENTS:
                break
    return events, None


def _fetch_event(cal_id: str, event_id: str) -> tuple[dict | None, dict | None, dict | None]:
    """Fetch one event by id. Returns (raw_item, norm_event, error_dict)."""
    status, data = kit.google_request(
        CONNECTOR_NAME,
        "GET",
        _event_url(cal_id, event_id),
        scopes=[SCOPE_READ],
        timeout_s=GET_TIMEOUT_S,
    )
    err = _check_google_response(status, data, for_event=True)
    if err is not None:
        return None, None, err
    if not isinstance(data, dict):
        return None, None, _fail("calendar_http", "Unexpected Google Calendar response.")
    ev = _norm_event(data)
    if ev is None:
        return None, None, _fail("not_found", "Event not found.")
    return data, ev, None


def _fetch_event_for_summary(calendar: str, event_id: str) -> tuple[dict | None, dict | None]:
    """Read-only lookup for Confirm summaries; never raises."""
    eid = _clean_event_id(event_id)
    if eid is None:
        return None, None
    _cal_key, cal_cfg, cal_err = _resolve_write_calendar(calendar)
    if cal_err is not None or cal_cfg is None:
        return None, None
    try:
        raw, ev, err = _fetch_event(cal_cfg["id"], eid)
        if err is not None:
            return None, None
        return raw, ev
    except Exception:  # noqa: BLE001
        return None, None


def _format_list_details(events: list[dict]) -> str:
    n = len(events)
    head = "1 event" if n == 1 else "%d events" % n
    if not events:
        return head
    parts = []
    for ev in events:
        title = ev["title"] or "Untitled"
        if ev["all_day"]:
            entry = "All day %s" % title
        else:
            t_lbl = _event_start_time_label(ev)
            entry = "%s %s" % (t_lbl, title) if t_lbl else title
        loc = (ev.get("location") or "").strip()
        if loc:
            entry = "%s (%s)" % (entry, loc)
        cal_lbl = (ev.get("calendar_label") or "").strip()
        if cal_lbl:
            entry = "%s [%s]" % (entry, cal_lbl)
        parts.append(entry)
    return "%s: %s" % (head, "; ".join(parts))


# ---------- Tools ----------

def list_events(start_date: str, end_date: str = "", calendar: str = "all") -> dict:
    """List events from start_date to end_date inclusive across one or all calendars (at most 14 days, 100 events)."""
    d1 = _parse_date(start_date)
    if d1 is None:
        return _fail("bad_input", "start_date must be YYYY-MM-DD.")
    if isinstance(end_date, str) and not end_date.strip():
        d2 = d1
    else:
        d2 = _parse_date(end_date)
        if d2 is None:
            return _fail("bad_input", "end_date must be YYYY-MM-DD.")
    if d2 < d1:
        return _fail("bad_input", "end_date cannot be before start_date.")
    if (d2 - d1).days + 1 > MAX_DAYS:
        return _fail("bad_input", "Date range cannot exceed %d days." % MAX_DAYS)

    targets, cal_key, cal_err = _resolve_list_calendars(calendar)
    if cal_err is not None or targets is None or cal_key is None:
        return cal_err

    merged: list[dict] = []
    for key, cal_cfg in targets:
        chunk, err = _fetch_events_window(key, cal_cfg, d1, d2)
        if err is not None:
            return err
        merged.extend(chunk)

    merged.sort(key=_event_sort_key)
    events = merged[:MAX_EVENTS]

    if cal_key == "all":
        note = "Checked the calendar for %s." % _fmt_day_range(d1, d2)
    else:
        note = "Checked the %s calendar for %s." % (targets[0][1]["label"], _fmt_day_range(d1, d2))

    has_untrusted = any(ev.get("from_others") is True for ev in events)
    extra = {"untrusted": True, "source": "calendar_invite"} if has_untrusted else {}
    return kit.ok(
        start_date=d1.isoformat(),
        end_date=d2.isoformat(),
        calendar=cal_key,
        count=len(events),
        events=events,
        log={
            "note": note,
            "details": _format_list_details(events),
        },
        **extra,
    )


def find_free_time(date: str, start_hour: int = 9, end_hour: int = 18, min_minutes: int = 30) -> dict:
    """Find free gaps across Main and Rivia calendars for one day between start_hour and end_hour."""
    d = _parse_date(date)
    if d is None:
        return _fail("bad_input", "date must be YYYY-MM-DD.")
    if not isinstance(start_hour, int) or isinstance(start_hour, bool) or not (0 <= start_hour <= 23):
        return _fail("bad_input", "start_hour must be an integer from 0 to 23.")
    if not isinstance(end_hour, int) or isinstance(end_hour, bool) or not (1 <= end_hour <= 24):
        return _fail("bad_input", "end_hour must be an integer from 1 to 24.")
    if end_hour <= start_hour:
        return _fail("bad_input", "end_hour must be after start_hour.")
    if not isinstance(min_minutes, int) or isinstance(min_minutes, bool) or not (1 <= min_minutes <= 1440):
        return _fail("bad_input", "min_minutes must be an integer from 1 to 1440.")

    events: list[dict] = []
    for key, cal_cfg in _calendars().items():
        if not cal_cfg.get("free_time"):
            continue
        chunk, err = _fetch_events_window(key, cal_cfg, d, d, skip_free=True)
        if err is not None:
            return err
        events.extend(chunk)

    day_start = datetime(d.year, d.month, d.day, 0, 0, 0, tzinfo=TZ)
    win_start = day_start + timedelta(hours=start_hour)
    win_end = day_start + timedelta(hours=end_hour)

    busy: list[tuple[datetime, datetime]] = []
    for ev in events:
        if ev["all_day"]:
            continue
        ev_s = _parse_rfc3339(ev["start"])
        ev_e = _parse_rfc3339(ev["end"])
        if ev_s is None or ev_e is None:
            continue
        bs = max(ev_s, win_start)
        be = min(ev_e, win_end)
        if be > bs:
            busy.append((bs, be))

    busy.sort()
    merged: list[tuple[datetime, datetime]] = []
    for bs, be in busy:
        if merged and bs <= merged[-1][1]:
            if be > merged[-1][1]:
                merged[-1] = (merged[-1][0], be)
        else:
            merged.append((bs, be))

    gap_dts: list[tuple[datetime, datetime]] = []
    cursor = win_start
    min_delta = timedelta(minutes=min_minutes)
    for bs, be in merged:
        if bs - cursor >= min_delta:
            gap_dts.append((cursor, bs))
        if be > cursor:
            cursor = be
    if win_end - cursor >= min_delta:
        gap_dts.append((cursor, win_end))

    gaps = [
        {
            "start": gs.strftime("%H:%M"),
            "end": ge.strftime("%H:%M"),
            "minutes": int((ge - gs).total_seconds() // 60),
        }
        for gs, ge in gap_dts
    ]
    if gap_dts:
        details = "; ".join(_fmt_time_range(gs, ge) for gs, ge in gap_dts)
    else:
        details = "No free gaps of at least %d min." % min_minutes

    has_untrusted = any(ev.get("from_others") is True for ev in events)
    extra = {"untrusted": True, "source": "calendar_invite"} if has_untrusted else {}
    return kit.ok(
        date=d.isoformat(),
        start_hour=start_hour,
        end_hour=end_hour,
        min_minutes=min_minutes,
        free=gaps,
        log={
            "note": "Looked for free time on %s." % _fmt_day(d),
            "details": details,
        },
        **extra,
    )


def _validate_add_inputs(title: str, start: str, end: str, location: str, notes: str):
    clean_title = title.strip() if isinstance(title, str) else ""
    if not clean_title:
        return None, _fail("bad_input", "Event title cannot be empty.")
    parsed_s = _parse_when(start)
    if parsed_s is None:
        return None, _fail("bad_input", "start must be YYYY-MM-DDTHH:MM or YYYY-MM-DD.")
    kind_s, val_s = parsed_s
    if isinstance(end, str) and not end.strip():
        kind_e = kind_s
        val_e = val_s if kind_s == "date" else (val_s + timedelta(hours=1))
    else:
        parsed_e = _parse_when(end)
        if parsed_e is None:
            return None, _fail("bad_input", "end must be YYYY-MM-DDTHH:MM or YYYY-MM-DD.")
        kind_e, val_e = parsed_e
        if kind_e != kind_s:
            return None, _fail("bad_input", "start and end must both be dates or both be date-times.")
        if kind_s == "date" and val_e < val_s:
            return None, _fail("bad_input", "end cannot be before start.")
        if kind_s == "dt" and val_e <= val_s:
            return None, _fail("bad_input", "end must be after start.")
    clean_loc = location.strip() if isinstance(location, str) else ""
    clean_notes = notes.strip() if isinstance(notes, str) else ""
    return {
        "title": clean_title,
        "kind": kind_s,
        "start": val_s,
        "end": val_e,
        "location": clean_loc,
        "notes": clean_notes,
    }, None


def add_event_summary(
    title: str,
    start: str,
    end: str = "",
    location: str = "",
    notes: str = "",
    calendar: str = "main",
) -> str:
    """Plain Confirm summary for calendar_add_event; never raises."""
    try:
        cal_lbl = _cal_label_for_summary(calendar)
        parsed, err = _validate_add_inputs(title, start, end, location, notes)
        if err is not None or parsed is None:
            clean_title = title.strip() if isinstance(title, str) else ""
            if clean_title:
                return "Add '%s' to %s" % (clean_title, cal_lbl)
            return "Add an event to %s" % cal_lbl
        t = parsed["title"]
        loc_part = (" (%s)" % parsed["location"]) if parsed["location"] else ""
        if parsed["kind"] == "date":
            d1, d2 = parsed["start"], parsed["end"]
            day_str = _fmt_day(d1) if d1 == d2 else _fmt_day_range(d1, d2)
            return "Add '%s' to %s on %s (all day)%s" % (t, cal_lbl, day_str, loc_part)
        s_dt, e_dt = parsed["start"], parsed["end"]
        if s_dt.date() == e_dt.date():
            return "Add '%s' to %s on %s, %s%s" % (t, cal_lbl, _fmt_day(s_dt.date()), _fmt_time_range(s_dt, e_dt), loc_part)
        return "Add '%s' to %s (%s)%s" % (t, cal_lbl, _fmt_time_range(s_dt, e_dt), loc_part)
    except Exception:  # noqa: BLE001
        return "Add an event to calendar"


def add_event(
    title: str,
    start: str,
    end: str = "",
    location: str = "",
    notes: str = "",
    calendar: str = "main",
) -> dict:
    """Create an event on Main or Rivia calendar (no attendees, sendUpdates=none)."""
    cal_key, cal_cfg, cal_err = _resolve_write_calendar(calendar, "add to")
    if cal_err is not None or cal_cfg is None or cal_key is None:
        return cal_err

    parsed, err = _validate_add_inputs(title, start, end, location, notes)
    if err is not None:
        return err

    if parsed["kind"] == "date":
        d1, d2 = parsed["start"], parsed["end"]
        gcal_end = d2 + timedelta(days=1)
        body = {
            "summary": parsed["title"],
            "start": {"date": d1.isoformat()},
            "end": {"date": gcal_end.isoformat()},
        }
        day_lbl = _fmt_day(d1)
        range_str = "all day" if d1 == d2 else "all day (%s)" % _fmt_day_range(d1, d2)
    else:
        s_dt, e_dt = parsed["start"], parsed["end"]
        body = {
            "summary": parsed["title"],
            "start": {"dateTime": s_dt.isoformat()},
            "end": {"dateTime": e_dt.isoformat()},
        }
        day_lbl = _fmt_day(s_dt.date())
        range_str = _fmt_time_range(s_dt, e_dt)

    if parsed["location"]:
        body["location"] = parsed["location"]
    if parsed["notes"]:
        body["description"] = parsed["notes"]

    status, data = kit.google_request(
        CONNECTOR_NAME,
        "POST",
        _events_url(cal_cfg["id"]),
        params={"sendUpdates": "none"},
        body=body,
        scopes=[SCOPE_WRITE],
    )
    req_err = _check_google_response(status, data, for_event=False)
    if req_err is not None:
        return req_err

    ev = _norm_event(data) if isinstance(data, dict) else None
    if ev is None:
        ev = {
            "id": str(data.get("id") or "") if isinstance(data, dict) else "",
            "title": parsed["title"],
            "start": body["start"].get("date") or body["start"].get("dateTime"),
            "end": body["end"].get("date") or body["end"].get("dateTime"),
            "all_day": parsed["kind"] == "date",
            "location": parsed["location"],
        }
    cal_label = cal_cfg["label"]
    ev["calendar"] = cal_key
    ev["calendar_label"] = cal_label

    loc_suffix = (", %s" % parsed["location"]) if parsed["location"] else ""
    return kit.ok(
        event=ev,
        log={
            "note": "Added an event to %s on %s." % (cal_label, day_lbl),
            "details": "'%s' %s%s [%s]" % (parsed["title"], range_str, loc_suffix, cal_label),
        },
    )


def _compute_new_when_for_change(old_ev: dict | None, start_raw: str, end_raw: str):
    """Compute (patch_start, patch_end, display_str, error_dict) for calendar_change_event."""
    has_start = isinstance(start_raw, str) and bool(start_raw.strip())
    has_end = isinstance(end_raw, str) and bool(end_raw.strip())
    if not has_start and not has_end:
        return None, None, "", None

    parsed_s = _parse_when(start_raw) if has_start else None
    if has_start and parsed_s is None:
        return None, None, "", _fail("bad_input", "start must be YYYY-MM-DDTHH:MM or YYYY-MM-DD.")
    parsed_e = _parse_when(end_raw) if has_end else None
    if has_end and parsed_e is None:
        return None, None, "", _fail("bad_input", "end must be YYYY-MM-DDTHH:MM or YYYY-MM-DD.")

    if has_start and has_end:
        kind_s, val_s = parsed_s
        kind_e, val_e = parsed_e
        if kind_s != kind_e:
            return None, None, "", _fail("bad_input", "start and end must both be dates or both be date-times.")
        if kind_s == "date":
            if val_e < val_s:
                return None, None, "", _fail("bad_input", "end cannot be before start.")
            ps = {"date": val_s.isoformat()}
            pe = {"date": (val_e + timedelta(days=1)).isoformat()}
            disp = "%s (all day)" % (_fmt_day(val_s) if val_s == val_e else _fmt_day_range(val_s, val_e))
            return ps, pe, disp, None
        if val_e <= val_s:
            return None, None, "", _fail("bad_input", "end must be after start.")
        ps = {"dateTime": val_s.isoformat()}
        pe = {"dateTime": val_e.isoformat()}
        disp = (
            "%s, %s" % (_fmt_day(val_s.date()), _fmt_time_range(val_s, val_e))
            if val_s.date() == val_e.date()
            else _fmt_time_range(val_s, val_e)
        )
        return ps, pe, disp, None

    if has_start:
        kind_s, val_s = parsed_s
        if kind_s == "date":
            span_days = 1
            if old_ev and old_ev.get("all_day"):
                od1 = _parse_date(old_ev.get("start"))
                od2 = _parse_date(old_ev.get("end"))
                if od1 is not None and od2 is not None and od2 > od1:
                    span_days = (od2 - od1).days
            val_e = val_s + timedelta(days=span_days - 1)
            ps = {"date": val_s.isoformat()}
            pe = {"date": (val_s + timedelta(days=span_days)).isoformat()}
            disp = "%s (all day)" % (_fmt_day(val_s) if val_s == val_e else _fmt_day_range(val_s, val_e))
            return ps, pe, disp, None
        dur = timedelta(hours=1)
        if old_ev and not old_ev.get("all_day"):
            os_dt = _parse_rfc3339(old_ev.get("start") or "")
            oe_dt = _parse_rfc3339(old_ev.get("end") or "")
            if os_dt is not None and oe_dt is not None and oe_dt > os_dt:
                dur = oe_dt - os_dt
        val_e = val_s + dur
        ps = {"dateTime": val_s.isoformat()}
        pe = {"dateTime": val_e.isoformat()}
        disp = (
            "%s, %s" % (_fmt_day(val_s.date()), _fmt_time_range(val_s, val_e))
            if val_s.date() == val_e.date()
            else _fmt_time_range(val_s, val_e)
        )
        return ps, pe, disp, None

    # Only end was given
    kind_e, val_e = parsed_e
    if kind_e == "date":
        if old_ev is not None:
            if not old_ev.get("all_day"):
                return None, None, "", _fail("bad_input", "end format must match the event's start format.")
            od1 = _parse_date(old_ev.get("start"))
            if od1 is not None and val_e < od1:
                return None, None, "", _fail("bad_input", "end cannot be before start.")
            disp = "%s (all day)" % (_fmt_day(od1) if od1 == val_e else _fmt_day_range(od1, val_e)) if od1 else _fmt_day(val_e)
        else:
            disp = "end %s (all day)" % _fmt_day(val_e)
        return None, {"date": (val_e + timedelta(days=1)).isoformat()}, disp, None

    if old_ev is not None:
        if old_ev.get("all_day"):
            return None, None, "", _fail("bad_input", "end format must match the event's start format.")
        os_dt = _parse_rfc3339(old_ev.get("start") or "")
        if os_dt is not None:
            if val_e <= os_dt:
                return None, None, "", _fail("bad_input", "end must be after start.")
            disp = (
                "%s, %s" % (_fmt_day(os_dt.date()), _fmt_time_range(os_dt, val_e))
                if os_dt.date() == val_e.date()
                else _fmt_time_range(os_dt, val_e)
            )
        else:
            disp = "%s, %s" % (_fmt_day(val_e.date()), _fmt_time(val_e))
    else:
        disp = "end %s, %s" % (_fmt_day(val_e.date()), _fmt_time(val_e))
    return None, {"dateTime": val_e.isoformat()}, disp, None


def change_event_summary(
    event_id: str,
    title: str = "",
    start: str = "",
    end: str = "",
    location: str = "",
    calendar: str = "main",
) -> str:
    """Plain Confirm summary for calendar_change_event (reads current event first); never raises."""
    try:
        cal_lbl = _cal_label_for_summary(calendar)
        raw, old_ev = _fetch_event_for_summary(calendar, event_id)
        is_recurring = bool(raw and raw.get("recurringEventId"))
        occ_suffix = " (this occurrence only)" if is_recurring else ""

        clean_title = title.strip() if isinstance(title, str) else ""
        clean_loc = location.strip() if isinstance(location, str) else ""
        has_time = (isinstance(start, str) and bool(start.strip())) or (isinstance(end, str) and bool(end.strip()))

        when_disp = ""
        if has_time:
            _ps, _pe, disp, w_err = _compute_new_when_for_change(old_ev, start, end)
            if w_err is None and disp:
                when_disp = disp
            elif isinstance(start, str) and start.strip():
                when_disp = start.strip()
            elif isinstance(end, str) and end.strip():
                when_disp = end.strip()

        if old_ev is not None:
            cur_title = old_ev["title"] or "Untitled event"
            cur_day = _event_day_label(old_ev)
            if has_time and when_disp and not clean_title and not clean_loc:
                return "Move '%s' on %s (%s) to %s%s" % (cur_title, cal_lbl, cur_day, when_disp, occ_suffix)
            parts = []
            if clean_title:
                parts.append("rename to '%s'" % clean_title)
            if has_time and when_disp:
                parts.append("move to %s" % when_disp)
            if clean_loc:
                parts.append("location '%s'" % clean_loc)
            if parts:
                return "Change '%s' on %s (%s): %s%s" % (cur_title, cal_lbl, cur_day, "; ".join(parts), occ_suffix)
            return "Change '%s' on %s (%s)%s" % (cur_title, cal_lbl, cur_day, occ_suffix)

        parts = []
        if clean_title:
            parts.append("title '%s'" % clean_title)
        if has_time and when_disp:
            parts.append("time %s" % when_disp)
        if clean_loc:
            parts.append("location '%s'" % clean_loc)
        if parts:
            return "Change event on %s: %s" % (cal_lbl, "; ".join(parts))
        return "Change an event on %s" % cal_lbl
    except Exception:  # noqa: BLE001
        return "Change a calendar event"


def change_event(
    event_id: str,
    title: str = "",
    start: str = "",
    end: str = "",
    location: str = "",
    calendar: str = "main",
) -> dict:
    """PATCH only the given fields of an event on Main or Rivia calendar (sendUpdates=none)."""
    cal_key, cal_cfg, cal_err = _resolve_write_calendar(calendar, "change events on")
    if cal_err is not None or cal_cfg is None or cal_key is None:
        return cal_err

    eid = _clean_event_id(event_id)
    if eid is None:
        return _fail("bad_input", "Invalid event_id.")

    clean_title = title.strip() if isinstance(title, str) else ""
    clean_loc = location.strip() if isinstance(location, str) else ""
    has_start = isinstance(start, str) and bool(start.strip())
    has_end = isinstance(end, str) and bool(end.strip())

    if not (clean_title or clean_loc or has_start or has_end):
        return _fail("bad_input", "Provide at least one field to change (title, start, end, or location).")

    # Pre-validate provided time syntax before touching Google.
    if has_start or has_end:
        _ps0, _pe0, _d0, pre_err = _compute_new_when_for_change(None, start, end)
        if pre_err is not None:
            return pre_err

    cal_id = cal_cfg["id"]
    cal_label = cal_cfg["label"]

    raw_old, old_ev, fetch_err = _fetch_event(cal_id, eid)
    if fetch_err is not None:
        return fetch_err
    is_recurring = bool(raw_old and raw_old.get("recurringEventId"))

    patch_body: dict = {}
    if clean_title:
        patch_body["summary"] = clean_title
    if clean_loc:
        patch_body["location"] = clean_loc
    if has_start or has_end:
        ps, pe, _disp, w_err = _compute_new_when_for_change(old_ev, start, end)
        if w_err is not None:
            return w_err
        if ps is not None and old_ev is not None:
            # Turning a timed event all-day (or the other way): send the other key as null so Google drops it.
            switch_to_date = "date" in ps and not old_ev.get("all_day")
            switch_to_timed = "dateTime" in ps and bool(old_ev.get("all_day"))
            if switch_to_date or switch_to_timed:
                stale = "dateTime" if switch_to_date else "date"
                ps = dict(ps)
                ps[stale] = None
                if pe is not None:
                    pe = dict(pe)
                    pe[stale] = None
        if ps is not None:
            patch_body["start"] = ps
        if pe is not None:
            patch_body["end"] = pe

    status, data = kit.google_request(
        CONNECTOR_NAME,
        "PATCH",
        _event_url(cal_id, eid),
        params={"sendUpdates": "none"},
        body=patch_body,
        scopes=[SCOPE_WRITE],
        timeout_s=WRITE_TIMEOUT_S,
    )
    req_err = _check_google_response(status, data, for_event=True)
    if req_err is not None:
        return req_err

    new_ev = _norm_event(data) if isinstance(data, dict) else None
    if new_ev is None:
        new_ev = dict(old_ev)
        if clean_title:
            new_ev["title"] = clean_title
        if clean_loc:
            new_ev["location"] = clean_loc
        if "start" in patch_body:
            new_ev["all_day"] = patch_body["start"].get("date") is not None
            new_ev["start"] = patch_body["start"].get("date") or patch_body["start"].get("dateTime")
        if "end" in patch_body:
            new_ev["end"] = patch_body["end"].get("date") or patch_body["end"].get("dateTime")
    new_ev["calendar"] = cal_key
    new_ev["calendar_label"] = cal_label

    occ_suffix = " (this occurrence only)" if is_recurring else ""
    return kit.ok(
        event=new_ev,
        single_occurrence=is_recurring,
        log={
            "note": "Changed an event in %s on %s." % (cal_label, _event_day_label(new_ev)),
            "details": "%s -> %s%s [%s]" % (_event_brief(old_ev), _event_brief(new_ev), occ_suffix, cal_label),
        },
    )


def delete_event_summary(event_id: str, calendar: str = "main") -> str:
    """Plain Confirm summary for calendar_delete_event (reads current event first); never raises."""
    try:
        cal_lbl = _cal_label_for_summary(calendar)
        raw, ev = _fetch_event_for_summary(calendar, event_id)
        if ev is None:
            return "Delete an event from %s" % cal_lbl
        title = ev["title"] or "Untitled event"
        is_recurring = bool(raw and raw.get("recurringEventId"))
        occ_suffix = " (this occurrence only)" if is_recurring else ""
        if ev["all_day"]:
            return "Delete '%s' from %s on %s (all day)%s" % (title, cal_lbl, _event_day_label(ev), occ_suffix)
        return "Delete '%s' from %s on %s, %s%s" % (title, cal_lbl, _event_day_label(ev), _event_start_time_label(ev), occ_suffix)
    except Exception:  # noqa: BLE001
        return "Delete a calendar event"


def delete_event(event_id: str, calendar: str = "main") -> dict:
    """Delete an event from Main or Rivia calendar by event_id (sendUpdates=none)."""
    cal_key, cal_cfg, cal_err = _resolve_write_calendar(calendar, "delete from")
    if cal_err is not None or cal_cfg is None or cal_key is None:
        return cal_err

    eid = _clean_event_id(event_id)
    if eid is None:
        return _fail("bad_input", "Invalid event_id.")

    cal_id = cal_cfg["id"]
    cal_label = cal_cfg["label"]

    raw_old, old_ev, fetch_err = _fetch_event(cal_id, eid)
    if fetch_err is not None:
        return fetch_err
    is_recurring = bool(raw_old and raw_old.get("recurringEventId"))

    status, data = kit.google_request(
        CONNECTOR_NAME,
        "DELETE",
        _event_url(cal_id, eid),
        params={"sendUpdates": "none"},
        scopes=[SCOPE_WRITE],
        timeout_s=WRITE_TIMEOUT_S,
    )
    req_err = _check_google_response(status, data, for_event=True)
    if req_err is not None:
        return req_err

    title = old_ev["title"] or "Untitled event"
    time_lbl = _event_start_time_label(old_ev)
    occ_suffix = " (this occurrence only)" if is_recurring else ""
    return kit.ok(
        deleted=True,
        event_id=eid,
        calendar=cal_key,
        calendar_label=cal_label,
        title=old_ev["title"],
        start=old_ev["start"],
        single_occurrence=is_recurring,
        log={
            "note": "Deleted an event from %s on %s." % (cal_label, _event_day_label(old_ev)),
            "details": "'%s' %s%s [%s]" % (title, time_lbl, occ_suffix, cal_label),
        },
    )


# ---------- Reminders (separate Rivia Reminders calendar; only these tools touch it) ----------

def _reminders_not_set_up() -> dict:
    return _fail("not_set_up", "The Rivia Reminders calendar isn't set up yet.")


def _reminder_when_label(ev: dict) -> str:
    """'Thu Dec 17, 9:00 AM' for a timed reminder, 'Thu Dec 17 (all day)' for an all-day one."""
    if ev.get("all_day"):
        d = _parse_date(ev.get("start"))
        return "%s (all day)" % _fmt_day(d) if d is not None else "all day"
    dt = _parse_rfc3339(ev.get("start") or "")
    if dt is None:
        return ""
    return "%s, %s" % (_fmt_day(dt.date()), _fmt_time(dt))


def _validate_reminder_inputs(title, when, repeat, notes):
    """Return (parsed, error). parsed has title, start (aware NY datetime), end, repeat, notes."""
    clean_title = title.strip() if isinstance(title, str) else ""
    if not clean_title:
        return None, _fail("bad_input", "Reminder title cannot be empty.")
    if len(clean_title) > REMINDER_MAX_TITLE:
        return None, _fail("bad_input", "Reminder title is too long (%d characters at most)." % REMINDER_MAX_TITLE)
    if repeat is None:
        clean_repeat = "none"
    elif isinstance(repeat, str):
        clean_repeat = repeat.strip().lower() or "none"
    else:
        clean_repeat = "?"
    if clean_repeat != "none" and clean_repeat not in _REPEAT_FREQ:
        return None, _fail("bad_input", "repeat must be none, daily, weekly, monthly or yearly.")
    parsed = _parse_when(when)
    if parsed is None:
        return None, _fail("bad_input", "when must be YYYY-MM-DDTHH:MM or YYYY-MM-DD.")
    kind, val = parsed
    if kind == "date":
        hour, minute = map(int, kit.quiet_hours_end().split(":"))
        local = datetime(val.year, val.month, val.day, hour, minute)
    else:
        local = val.replace(tzinfo=None, second=0, microsecond=0)
    try:
        while True:
            # fold=0 selects the first occurrence. A gap changes the wall time
            # on a UTC round trip, so step forward to the first valid minute.
            start = local.replace(tzinfo=TZ, fold=0)
            start_utc = start.astimezone(timezone.utc)
            if start_utc.astimezone(TZ).replace(tzinfo=None) == local:
                break
            local += timedelta(minutes=1)
        end = (start_utc + timedelta(minutes=REMINDER_MINUTES)).astimezone(TZ)
    except OverflowError:
        return None, _fail("bad_input", "Reminder time is outside the supported date range.")
    if start_utc <= kit.now().astimezone(timezone.utc):
        return None, _fail("bad_input", "That time has already passed. A reminder needs a time in the future.")
    clean_notes = notes.strip() if isinstance(notes, str) else ""
    return {
        "title": clean_title,
        "start": start,
        "end": end,
        "repeat": clean_repeat,
        "notes": clean_notes,
    }, None


def _repeat_label(repeat: str) -> str:
    return "" if repeat == "none" else ", repeats %s" % repeat


def reminder_add_summary(title: str, when: str, repeat: str = "none", notes: str = "") -> str:
    """Plain Confirm summary for calendar_reminder_add; never raises."""
    try:
        parsed, err = _validate_reminder_inputs(title, when, repeat, notes)
        if err is not None or parsed is None:
            clean_title = title.strip() if isinstance(title, str) else ""
            if clean_title:
                return "Add reminder '%s'" % clean_title
            return "Add a reminder"
        return "Add reminder '%s' for %s, %s%s" % (
            parsed["title"],
            _fmt_day(parsed["start"].date()),
            _fmt_time(parsed["start"]),
            _repeat_label(parsed["repeat"]),
        )
    except Exception:  # noqa: BLE001
        return "Add a reminder"


def reminder_add(title: str, when: str, repeat: str = "none", notes: str = "") -> dict:
    """Create a 15-minute reminder event on the Rivia Reminders calendar (Google's popup fires at its start)."""
    cal_cfg = _load_reminders_calendar()
    if cal_cfg is None:
        return _reminders_not_set_up()
    parsed, err = _validate_reminder_inputs(title, when, repeat, notes)
    if err is not None or parsed is None:
        return err

    tz_name = "America/New_York"
    desc = "%s\nAdded by Rivia" % parsed["notes"] if parsed["notes"] else "Added by Rivia"
    body = {
        "summary": parsed["title"],
        "description": desc,
        "start": {"dateTime": parsed["start"].isoformat(), "timeZone": tz_name},
        "end": {"dateTime": parsed["end"].isoformat(), "timeZone": tz_name},
        "reminders": {"useDefault": False, "overrides": [{"method": "popup", "minutes": 0}]},
    }
    if parsed["repeat"] != "none":
        body["recurrence"] = ["RRULE:FREQ=%s" % _REPEAT_FREQ[parsed["repeat"]]]

    status, data = kit.google_request(
        CONNECTOR_NAME,
        "POST",
        _events_url(cal_cfg["id"]),
        params={"sendUpdates": "none"},
        body=body,
        scopes=[SCOPE_WRITE],
    )
    req_err = _check_google_response(status, data, for_event=False)
    if req_err is not None:
        return req_err

    when_lbl = "%s, %s" % (_fmt_day(parsed["start"].date()), _fmt_time(parsed["start"]))
    eid = str(data.get("id") or "") if isinstance(data, dict) else ""
    return kit.ok(
        reminder={
            "id": eid,
            "title": parsed["title"],
            "when": when_lbl,
            "start": parsed["start"].isoformat(),
            "repeat": parsed["repeat"],
        },
        log={
            "note": "Set a reminder for %s." % _fmt_day(parsed["start"].date()),
            "details": "'%s' %s%s" % (parsed["title"], when_lbl, _repeat_label(parsed["repeat"])),
        },
    )


def _repeat_from_recurrence(recurrence) -> str:
    """Read the repeat name out of a repeating event's RRULE; 'repeats' when it isn't one of ours."""
    if isinstance(recurrence, list):
        for rule in recurrence:
            if isinstance(rule, str) and rule.upper().startswith("RRULE:"):
                m = re.search(r"FREQ=([A-Z]+)", rule.upper())
                if m:
                    for name, freq in _REPEAT_FREQ.items():
                        if freq == m.group(1):
                            return name
    return "repeats"


def reminder_list(days: int = 30) -> dict:
    """List upcoming reminders from now for days (1-366), at most 100, each with id, title, when, repeat."""
    if not isinstance(days, int) or isinstance(days, bool) or not (1 <= days <= REMINDER_MAX_DAYS):
        return _fail("bad_input", "days must be a whole number from 1 to %d." % REMINDER_MAX_DAYS)
    cal_cfg = _load_reminders_calendar()
    if cal_cfg is None:
        return _reminders_not_set_up()

    start = kit.now()
    start_utc = start.astimezone(timezone.utc)
    params = {
        "timeMin": start.isoformat(),
        "timeMax": (start + timedelta(days=days)).isoformat(),
        "singleEvents": "true",
        "orderBy": "startTime",
        "maxResults": str(MAX_EVENTS),
    }
    upcoming = []
    deadline = time.monotonic() + REMINDER_LIST_BUDGET_S

    def left() -> float:
        return deadline - time.monotonic()

    pages, partial, asked = 0, False, set()
    while len(upcoming) < MAX_EVENTS:
        if pages >= REMINDER_MAX_PAGES or left() < 1:
            partial = True   # more pages may exist, unread
            break
        pages += 1
        asked.add(json.dumps(params, sort_keys=True))
        status, data = kit.google_request(
            CONNECTOR_NAME,
            "GET",
            _events_url(cal_cfg["id"]),
            params=params,
            scopes=[SCOPE_READ],
            timeout_s=max(1, min(REMINDER_LIST_TIMEOUT_S, int(left()))),
        )
        err = _check_google_response(status, data, for_event=False)
        if err is not None:
            if pages == 1:
                return err
            partial = True   # a later page failed: keep what the earlier pages gave
            break
        page = data if isinstance(data, dict) else {}
        items = page.get("items")
        if isinstance(items, list):
            for item in items:
                ev = _norm_event(item)
                if ev is None:
                    continue
                event_start = _parse_rfc3339(ev["start"])
                # Google's timeMin filters by end time, so an ongoing event
                # can still arrive in a page.
                if event_start is None or event_start.astimezone(timezone.utc) < start_utc:
                    continue
                upcoming.append((item, ev))
                if len(upcoming) >= MAX_EVENTS:
                    break
        nxt = kit.google_next_page(params, page)
        if nxt is None:
            break
        if json.dumps(nxt, sort_keys=True) in asked:   # Google pointed back at a page already read
            partial = True
            break
        params = nxt

    reminders: list[dict] = []
    masters: dict[str, str] = {}
    has_untrusted = False
    for item, ev in upcoming:
        series_id = item.get("recurringEventId")
        repeat = "none"
        if isinstance(series_id, str) and series_id:
            if series_id not in masters:
                label = "repeats"
                clean_series = _clean_event_id(series_id)
                if clean_series is not None and left() < 1:
                    partial = True   # no time left to read this series' repeat
                if clean_series is not None and left() >= 1:
                    m_status, m_data = kit.google_request(
                        CONNECTOR_NAME,
                        "GET",
                        _event_url(cal_cfg["id"], clean_series),
                        scopes=[SCOPE_READ],
                        timeout_s=max(1, min(REMINDER_MASTER_TIMEOUT_S, int(left()))),
                    )
                    if 200 <= m_status < 300 and isinstance(m_data, dict):
                        label = _repeat_from_recurrence(m_data.get("recurrence"))
                masters[series_id] = label
            repeat = masters[series_id]
        from_others = _is_from_others(item, REMINDERS_KEY)
        has_untrusted = has_untrusted or from_others
        reminders.append({
            "id": ev["id"],
            "title": ev["title"],
            "when": _reminder_when_label(ev),
            "start": ev["start"],
            "repeat": repeat,
            "from_others": from_others,
        })

    n = len(reminders)
    head = "1 reminder" if n == 1 else "%d reminders" % n
    if reminders:
        details = "%s: %s" % (head, "; ".join(
            "%s %s%s" % (r["when"], r["title"] or "Untitled", "" if r["repeat"] == "none" else " (%s)" % r["repeat"])
            for r in reminders
        ))
    else:
        details = head
    extra = {"untrusted": True, "source": "calendar_invite"} if has_untrusted else {}
    if partial:
        # Say so, so she never reports "no reminders" after a search that didn't finish.
        extra["partial"] = True
        extra["note"] = "Google didn't return every page in time; there may be more reminders than these."
        details += " (partial)"
    return kit.ok(
        days=days,
        count=n,
        reminders=reminders,
        log={
            "note": "Checked the reminders for the next %d days." % days,
            "details": details,
        },
        **extra,
    )


def _as_bool(raw) -> bool | None:
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str) and raw.strip().lower() in ("true", "false"):
        return raw.strip().lower() == "true"
    return None


def reminder_delete_summary(event_id: str, whole_series: bool = False) -> str:
    """Plain Confirm summary for calendar_reminder_delete (reads the reminder first); never raises."""
    try:
        cal_cfg = _load_reminders_calendar()
        eid = _clean_event_id(event_id)
        if cal_cfg is None or eid is None:
            return "Delete a reminder"
        raw, ev, err = _fetch_event(cal_cfg["id"], eid)
        if err is not None or ev is None:
            return "Delete a reminder"
        title = ev["title"] or "Untitled reminder"
        when_lbl = _reminder_when_label(ev)
        recurring = bool(raw and (raw.get("recurringEventId") or raw.get("recurrence")))
        series = _as_bool(whole_series) is True
        if recurring and series:
            return "Delete the whole repeating reminder '%s'" % title
        suffix = " (this one only)" if recurring else ""
        return "Delete reminder '%s' on %s%s" % (title, when_lbl, suffix)
    except Exception:  # noqa: BLE001
        return "Delete a reminder"


def reminder_delete(event_id: str, whole_series: bool = False) -> dict:
    """Delete one reminder occurrence, or the whole repeating reminder when whole_series is true."""
    cal_cfg = _load_reminders_calendar()
    if cal_cfg is None:
        return _reminders_not_set_up()
    eid = _clean_event_id(event_id)
    if eid is None:
        return _fail("bad_input", "Invalid event_id.")
    series = _as_bool(whole_series)
    if series is None:
        return _fail("bad_input", "whole_series must be true or false.")

    cal_id = cal_cfg["id"]
    raw_old, old_ev, fetch_err = _fetch_event(cal_id, eid)
    if fetch_err is not None:
        return fetch_err
    series_id = raw_old.get("recurringEventId") if isinstance(raw_old, dict) else None
    is_master = isinstance(raw_old, dict) and bool(raw_old.get("recurrence"))
    target = eid
    if series:
        if isinstance(series_id, str) and series_id:
            target = _clean_event_id(series_id)
            if target is None:
                return _fail("bad_input", "Invalid event_id.")
    elif is_master:
        # Deleting a repeating reminder's own id would remove every occurrence, so it needs the explicit flag.
        return _fail(
            "bad_input",
            "That reminder repeats. Delete one occurrence by its id from the reminder list, "
            "or set whole_series to true to delete the whole repeating reminder.",
        )
    recurring = is_master or bool(series_id)

    status, data = kit.google_request(
        CONNECTOR_NAME,
        "DELETE",
        _event_url(cal_id, target),
        params={"sendUpdates": "none"},
        scopes=[SCOPE_WRITE],
        timeout_s=WRITE_TIMEOUT_S,
    )
    req_err = _check_google_response(status, data, for_event=True)
    if req_err is not None:
        return req_err

    title = old_ev["title"] or "Untitled reminder"
    whole = bool(series and recurring)
    when_lbl = _reminder_when_label(old_ev)
    if whole:
        details = "'%s' (whole repeating reminder)" % title
    else:
        details = "'%s' %s%s" % (title, when_lbl, " (this one only)" if recurring else "")
    return kit.ok(
        deleted=True,
        event_id=target,
        whole_series=whole,
        title=old_ev["title"],
        start=old_ev["start"],
        log={
            "note": "Deleted a reminder.",
            "details": details,
        },
    )
