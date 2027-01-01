# rivia_gcal.py: Google sign-in and Calendar reads. Plain urllib, no Google library.
#
#   python rivia_gcal.py google-login
#   python rivia_gcal.py events <day>
#   python rivia_gcal.py signin-check
#   python rivia_gcal.py backup
#
# Client id/secret come from the environment (rivia.sh loads ~/.rivia/.env).
# The refresh token is saved to ~/.rivia/google_token.json, mode 600.
# Never print or log token values.
#
# Sign-in listens on 127.0.0.1 (PKCE + state). Chrome reaching that listener
# from the tablet is unverified; if the page doesn't load, paste the address
# from the browser bar. Google's "code on another device" flow is not used:
# it cannot request Calendar scopes.
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from queue import Empty, Queue
from zoneinfo import ZoneInfo

from rivia_google import (  # noqa: F401  Google credentials and tokens (core); re-exported here
    TZ,
    SCOPE_READ,
    SCOPE_DRIVE_FILE,
    REQUIRED_SCOPES,
    SCOPES_WRITE,
    SCOPE_ALL,
    OIDC_SCOPES,
    AUTH_URL,
    TOKEN_URL,
    HTTP_TIMEOUT,
    CLOCK_GAP_S,
    TOKEN_SKEW_S,
    FIX_LOGIN,
    FIX_RELOGIN,
    GcalError,
    auth_url,
    token_url,
    dot_dir,
    token_path,
    load_google_env,
    client_creds,
    pkce,
    reset_clock,
    note_clock,
    clock_status,
    web_client_creds,
    creds_for,
    scope_set,
    granted_scopes,
    has_scopes,
    missing_scopes,
    scopes_payload,
    BASE_GROUP,
    allowed_scopes,
    login_scope,
    require_scopes,
    fail_payload,
    http_request,
    exchange_code,
    refresh_access,
    token_lock,
    save_locked,
    same_account,
    clean_scopes,
    safe_error_code,
    load_tokens,
    save_tokens,
    access_token,
)

EVENTS_URL = "https://www.googleapis.com/calendar/v3/calendars/primary/events"
DRIVE_UPLOAD_URL = "https://www.googleapis.com/upload/drive/v3/files"
DRIVE_BACKUP_MIME = "application/octet-stream"
def events_url():
    return os.environ.get("RIVIA_GOOGLE_EVENTS_URL", EVENTS_URL)


DRIVE_FILES_URL = "https://www.googleapis.com/drive/v3/files"
DRIVE_FOLDER_MIME = "application/vnd.google-apps.folder"
# Jordan, Dec 5: the Rivia folder holds everything Rivia needs to start on a new device; the History Ledger holds only
# previous versions; folders Rivia edits carry a mark saying so. Both are made by Rivia (drive.file can only write
# into folders it made); Jordan drags them into his Rivia folder once and Rivia keeps using them by id.
MANAGED_MARK = "[Rivia-managed]"
LEDGER_FOLDER_NAME = "Rivia (History Ledger) " + MANAGED_MARK
LIVE_FOLDER_NAME = "Rivia (Live) " + MANAGED_MARK
LEDGER_FOLDER_NOTE = ("Rivia-managed: Rivia's daily backup adds files here. Only previous versions of Rivia's files "
                      "(older copies and .bak files). Nothing here is ever deleted.")
LIVE_FOLDER_NOTE = ("Rivia-managed: Rivia's daily backup keeps everything here up to date. Everything needed to start "
                    "Rivia on a new device; see RESTORE.md. Before a file is replaced, its old version goes to the "
                    "History Ledger.")
IMAGES_FOLDER_NAME = "images " + MANAGED_MARK
IMAGES_FOLDER_NOTE = ("Rivia-managed: photos and screenshots Jordan sent Rivia, one file each, named <day>_<sha256>.jpg. "
                      "Each goes up once and never changes; deleting one on the tablet never deletes it here.")


def drive_files_url():
    return (os.environ.get("RIVIA_GOOGLE_DRIVE_FILES_URL", DRIVE_FILES_URL) or DRIVE_FILES_URL).rstrip("/")


def drive_upload_url():
    return (os.environ.get("RIVIA_GOOGLE_DRIVE_UPLOAD_URL", DRIVE_UPLOAD_URL) or DRIVE_UPLOAD_URL).rstrip("/")


WEEKDAYS = {
    "monday": 0, "mon": 0,
    "tuesday": 1, "tue": 1, "tues": 1,
    "wednesday": 2, "wed": 2,
    "thursday": 3, "thu": 3, "thur": 3, "thurs": 3,
    "friday": 4, "fri": 4,
    "saturday": 5, "sat": 5,
    "sunday": 6, "sun": 6,
}


def resolve_day(s, now=None):
    """today, tomorrow, a weekday name meaning the next one (including today), or YYYY-MM-DD.

    Returns (date, asked_label). Times are America/New_York.
    """
    raw = (s or "").strip()
    if not raw:
        raise GcalError("bad_day", "usage: rivia sched events <day>", step="input")
    key = raw.lower()
    today = (now or datetime.now(TZ)).date()
    if key in ("today",):
        return today, "today"
    if key in ("tomorrow",):
        return today + timedelta(days=1), "tomorrow"
    if key in WEEKDAYS:
        want = WEEKDAYS[key]
        ahead = (want - today.weekday()) % 7
        return today + timedelta(days=ahead), raw.lower()
    try:
        y, m, d = map(int, raw.split("-"))
        return date(y, m, d), raw
    except ValueError:
        raise GcalError(
            "bad_day",
            "Day must be today, tomorrow, a weekday name, or YYYY-MM-DD: %s" % raw,
            step="input",
        )


def day_window(day: date):
    start = datetime(day.year, day.month, day.day, 0, 0, 0, tzinfo=TZ)
    end = start + timedelta(days=1)
    return start.isoformat(), end.isoformat()


def norm_google_event(item):
    """Map a Google Calendar event to {title, start, end, location, all_day}. None if cancelled or unusable."""
    if not isinstance(item, dict):
        return None
    if (item.get("status") or "").lower() == "cancelled":
        return None
    start, end = item.get("start") or {}, item.get("end") or {}
    title = str(item.get("summary") or item.get("title") or "")
    location = str(item.get("location") or "")
    if "date" in start and "dateTime" not in start:
        return {
            "title": title,
            "start": start.get("date"),
            "end": (end or {}).get("date") or start.get("date"),
            "location": location,
            "all_day": True,
        }
    dt_s = start.get("dateTime")
    dt_e = end.get("dateTime")
    if not dt_s or not dt_e:
        return None
    return {"title": title, "start": dt_s, "end": dt_e, "location": location, "all_day": False}


def parse_redirect(text):
    """Extract code/state/error from a pasted redirect address or a query string."""
    raw = (text or "").strip().strip("'\"")
    if not raw:
        raise GcalError("bad_redirect", "Paste the full address from the browser bar.", step="input")
    if "://" not in raw and raw.startswith("/"):
        raw = "http://127.0.0.1" + raw
    elif "://" not in raw and ("code=" in raw or "error=" in raw or raw.startswith("?")):
        raw = "http://127.0.0.1/" + (raw if raw.startswith("?") else "?" + raw)
    parts = urllib.parse.urlparse(raw)
    qs = urllib.parse.parse_qs(parts.query)
    if parts.fragment:
        # some clients put the query in the fragment
        qs_f = urllib.parse.parse_qs(parts.fragment)
        for k, v in qs_f.items():
            qs.setdefault(k, v)
    error = (qs.get("error") or [None])[0]
    code = (qs.get("code") or [None])[0]
    state = (qs.get("state") or [None])[0]
    return {"error": error, "code": code, "state": state, "raw": raw}


def authorize_url(redirect_uri, state, challenge, scope=SCOPE_READ):
    cid, _ = client_creds()
    q = urllib.parse.urlencode({
        "client_id": cid,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": scope,
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "access_type": "offline",
        "prompt": "consent",
    })
    return auth_url() + "?" + q


class _LoopbackHandler(BaseHTTPRequestHandler):
    queue: Queue
    page = ("<!doctype html><meta charset=utf-8><title>Rivia</title>"
            "<body style='font-family:sans-serif;padding:2em'><h1>Signed in to Rivia</h1>"
            "<p>You can close this tab and return to Termux.</p></body>")
    err_page = ("<!doctype html><meta charset=utf-8><title>Rivia</title>"
                "<body style='font-family:sans-serif;padding:2em'><h1>Sign-in didn't finish</h1>"
                "<p>Return to Termux for the error, or paste this address there if asked.</p></body>")

    def do_GET(self):
        parsed = parse_redirect(self.path)
        ok = bool(parsed.get("code") and parsed.get("state")) and not parsed.get("error")
        body = (self.page if ok else self.err_page).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        self.queue.put(("http", parsed))

    def log_message(self, *a):
        pass


def start_loopback(queue):
    class Handler(_LoopbackHandler):
        pass
    Handler.queue = queue
    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    redirect_uri = "http://127.0.0.1:%d/" % port
    return server, redirect_uri


def _stdin_reader(queue, stdin):
    try:
        line = stdin.readline()
    except Exception:  # noqa: BLE001
        return
    if line:
        queue.put(("paste", line))


def wait_for_redirect(queue, timeout=300, stdin=None):
    """Wait for the loopback request or a pasted address. timeout is seconds."""
    if stdin is None:
        stdin = sys.stdin
    reader = None
    # Only start a paste reader when we can actually read a line (a TTY, or a
    # test that passed a file). Non-interactive with no stdin stays on HTTP.
    if stdin and not stdin.closed and (stdin.isatty() or stdin is not sys.stdin):
        reader = threading.Thread(target=_stdin_reader, args=(queue, stdin), daemon=True)
        reader.start()
    try:
        source, payload = queue.get(timeout=timeout)
    except Empty:
        raise GcalError("login_timeout",
                        "No sign-in came back. Re-run rivia sched google-login, keep Termux in "
                        "the foreground, and if Chrome can't load 127.0.0.1, paste the address "
                        "from the browser bar.")
    if source == "paste":
        return parse_redirect(payload)
    return payload


def _app_login_email():
    return (os.environ.get("RIVIA_LOGIN_EMAIL") or "").strip()


def _check_desktop_account(id_token):
    """The desktop sign-in must be the app's Google account (RIVIA_LOGIN_EMAIL), the same check the phone sign-in
    does, and the same one as the saved token's account when that is known. Returns Google's account id (`sub`)."""
    import rivia_applogin as applogin
    cid, _ = client_creds()
    try:
        claims = applogin.check_id_token(id_token, cid, _app_login_email())
    except applogin.Refused as e:
        raise GcalError("wrong_account", "This Google account is not the one Rivia signs in with (%s)." % e.reason,
                        step="auth")
    sub = claims.get("sub") if isinstance(claims.get("sub"), str) else None
    try:
        saved = load_tokens()
    except GcalError:
        saved = None
    if saved and same_account(saved, sub) is False:
        raise GcalError("wrong_account", "This Google account is not the one already saved.", step="auth")
    return sub


def google_login(*, open_browser=True, timeout=300, stdin=None, scope=None):
    if scope is None:
        scope = login_scope()
    requested = scope_set(scope)
    if set(REQUIRED_SCOPES) - requested:
        raise GcalError(
            "missing_scopes",
            FIX_RELOGIN,
            step="input",
        )
    unknown = requested - allowed_scopes()
    if unknown:
        raise GcalError(
            "bad_scope",
            "Unknown Google scope.",
            step="input",
        )
    client_creds()
    verifier, challenge = pkce()
    state = secrets.token_urlsafe(24)
    queue: Queue = Queue()
    server, redirect_uri = start_loopback(queue)
    try:
        url = authorize_url(redirect_uri, state, challenge,
                            scope=scope + (" openid email" if _app_login_email() else ""))
        print("Sign in with Google in the tablet's browser.", file=sys.stderr)
        print(url, file=sys.stderr)
        print(file=sys.stderr)
        print("Chrome reaching 127.0.0.1 from the tablet is not guaranteed. If the page",
              file=sys.stderr)
        print("doesn't load (or Android pauses Termux), copy the address from the",
              file=sys.stderr)
        print("browser bar and paste it here, then press Enter.", file=sys.stderr)
        print(file=sys.stderr)
        if open_browser:
            opened = _open_browser(url)
            if opened:
                print("Opened the link with termux-open-url (or $BROWSER).", file=sys.stderr)
            else:
                print("Could not open a browser automatically. Open the link above yourself.",
                      file=sys.stderr)
        print("Waiting for the browser or a pasted address...", file=sys.stderr)
        parsed = wait_for_redirect(queue, timeout=timeout, stdin=stdin)
        if parsed.get("error"):
            raise GcalError("login_denied", "Google returned %s. Sign-in was not completed." % safe_error_code(parsed["error"]),
                            step="input")
        if not parsed.get("code"):
            raise GcalError("bad_redirect", "That address had no code. Paste the full address from the bar.",
                            step="input")
        if parsed.get("state") != state:
            raise GcalError("bad_state", "The state on the redirect did not match. Try rivia sched google-login again.",
                            step="input")
        tokens = exchange_code(parsed["code"], verifier, redirect_uri)
        expiry = int(time.time()) + int(tokens.get("expires_in") or 3600)
        tokens["expiry"] = expiry
        granted_str = tokens.get("scope") or ""
        if scope_set(granted_str) - (allowed_scopes() | OIDC_SCOPES):
            raise GcalError(
                "bad_scope",
                "Unknown Google scope.",
                step="auth",
            )
        if missing_scopes(*REQUIRED_SCOPES, tokens={"scope": granted_str}):   # what was granted, not what was asked
            raise GcalError("missing_scopes", FIX_RELOGIN, step="auth")
        tokens["scope"] = granted_str
        if _app_login_email():
            tokens["account"] = _check_desktop_account(tokens.get("id_token"))
        save_locked(tokens)
        path = token_path()
        status = clock_status()
        status.update(scopes_payload(tokens))
        return {"ok": True, "saved": path, "scope": tokens["scope"],
                "scopes": status["scopes"], "scopes_complete": status["scopes_complete"],
                "status": status}
    finally:
        try:
            server.shutdown()
        except Exception:  # noqa: BLE001
            pass
        try:
            server.server_close()
        except Exception:  # noqa: BLE001
            pass


def _open_browser(url):
    # Prefer Termux; never fail the login if this is missing. Shared storage is
    # noexec, but these are PATH binaries in Termux home, not in ~/storage/shared.
    for cmd in (("termux-open-url", url), ("termux-open", url)):
        try:
            import subprocess
            r = subprocess.run(cmd, timeout=5, capture_output=True)
            if r.returncode == 0:
                return True
        except (OSError, subprocess.TimeoutExpired):
            pass
    browser = os.environ.get("BROWSER")
    if browser:
        try:
            import subprocess
            r = subprocess.run((browser, url), timeout=5, capture_output=True)
            return r.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False
    return False


# Auth failures that mean the owner needs to sign in again.
AUTH_FAIL_CODES = frozenset({"calendar_login_expired", "calendar_token", "no_refresh_token"})
NOTICE_DAY_KEY = "gcal_login_notice_day"
CHECK_DAY_KEY = "gcal_signin_check_day"
NOTIFY_TITLE = "Rivia"
NOTIFY_CONTENT = "Google sign-in expired. Run rivia sched google-login"
NOTIFY_SCOPE_CONTENT = "Google sign-in needs the Drive backup scope. Run rivia sched google-login"
SCOPE_NOTICE_DAY_KEY = "gcal_scope_notice_day"
PERM_NOTICE_KEY = "gcal_permission_announced"   # JSON list: the missing scopes already announced (T171)
NOTIFY_TIMEOUT_S = 8
DEFAULT_CHECK_HOUR = 5
DEFAULT_CHECK_MINUTE = 30
DEFAULT_CHECK_INTERVAL_S = 60


def is_auth_failure(err):
    if not isinstance(err, GcalError):
        return False
    if err.code in AUTH_FAIL_CODES:
        return True
    return "invalid_grant" in str(err).lower()


def record_calendar_auth_failure(err, now=None):
    """Remember an auth/refresh failure from a calendar read (from the 05:30 sign-in
    check or any other calendar read).

    At most one record per New York day. Returns whether this is the first
    failure today so a notifier can hook in (Termux notification, not the
    phone app — there is no unsolicited app inbox).
    """
    if not is_auth_failure(err):
        return {"first_today": False, "reason": "not_auth"}
    day = (now or datetime.now(TZ)).date().isoformat()
    try:
        con = _state_db()
        try:
            last = _store().get_meta(con, NOTICE_DAY_KEY)
            if last == day:
                return {"first_today": False, "reason": "already_today", "day": day}
            _store().set_meta(con, NOTICE_DAY_KEY, day)
            _store().set_meta(con, "gcal_login_notice", FIX_LOGIN)
            return {"first_today": True, "reason": "recorded", "day": day, "fix": FIX_LOGIN}
        finally:
            con.close()
    except Exception:  # noqa: BLE001
        return {"first_today": True, "reason": "no_db", "fix": FIX_LOGIN}


def post_termux_notification(content, title=NOTIFY_TITLE):
    """Post an Android notification via Termux:API. Never raises.

    If termux-notification is missing (a dev box, or Termux:API not
    installed), log and continue so the server stays up.
    """
    cmd = ["termux-notification", "--title", title, "--content", content]
    try:
        r = subprocess.run(cmd, timeout=NOTIFY_TIMEOUT_S, capture_output=True)
        if r.returncode != 0:
            print("rivia: termux-notification failed (exit %s); continuing." % r.returncode,
                  file=sys.stderr)
            return {"ok": False, "reason": "exit", "code": r.returncode}
        return {"ok": True}
    except FileNotFoundError:
        print("rivia: termux-notification not found; continuing.", file=sys.stderr)
        return {"ok": False, "reason": "missing"}
    except subprocess.TimeoutExpired:
        print("rivia: termux-notification timed out; continuing.", file=sys.stderr)
        return {"ok": False, "reason": "timeout"}
    except Exception as e:  # noqa: BLE001
        print("rivia: termux-notification failed (%s); continuing." % type(e).__name__,
              file=sys.stderr)
        return {"ok": False, "reason": "error"}


def post_signin_expired_notification():
    return post_termux_notification(NOTIFY_CONTENT)


def maybe_notify_signin_expired(err, now=None):
    """Record an auth/refresh failure and, on the first one today, notify
    via termux-notification. Safe for the 05:30 sign-in check and any
    other calendar read. Never writes to the calendar.
    """
    rec = record_calendar_auth_failure(err, now=now)
    if not rec.get("first_today"):
        rec = dict(rec, notified=False)
        return rec
    sent = post_signin_expired_notification()
    rec = dict(rec, notified=bool(sent.get("ok")), notify=sent)
    return rec


def maybe_notify_missing_scopes(now=None):
    """Once per New York day, remind the owner to re-sign in for the Drive backup scope.

    Does not treat the existing calendar read token as expired: reads keep
    working. Never raises.
    """
    day = (now or datetime.now(TZ)).date().isoformat()
    try:
        last = _meta_get(SCOPE_NOTICE_DAY_KEY)
        if last == day:
            return {"first_today": False, "reason": "already_today", "day": day, "notified": False}
        try:
            _meta_set(SCOPE_NOTICE_DAY_KEY, day)
        except Exception:  # noqa: BLE001
            pass
        sent = post_termux_notification(NOTIFY_SCOPE_CONTENT)
        return {"first_today": True, "reason": "recorded", "day": day,
                "notified": bool(sent.get("ok")), "notify": sent, "fix": FIX_RELOGIN}
    except Exception:  # noqa: BLE001
        sent = post_termux_notification(NOTIFY_SCOPE_CONTENT)
        return {"first_today": True, "reason": "no_db", "notified": bool(sent.get("ok")),
                "notify": sent, "fix": FIX_RELOGIN}


def _plain_names(groups):
    labels = [g["label"] for g in groups]
    if len(labels) <= 1:
        return "".join(labels)
    return ", ".join(labels[:-1]) + " and " + labels[-1]


def permission_notice_text(groups):
    """One plain sentence naming the connectors that need permission again. No tokens, no addresses."""
    return "%s need your permission again: Connectors, then %s" % (_plain_names(groups), groups[0]["label"])


def _marker():
    try:
        raw = _meta_get(PERM_NOTICE_KEY)
        return set(json.loads(raw)) if raw else set()
    except Exception:  # noqa: BLE001
        return set()


def _set_marker(scopes):
    try:
        _meta_set(PERM_NOTICE_KEY, json.dumps(sorted(scopes)))
        return True
    except Exception:  # noqa: BLE001
        return False


def sync_permission_marker():
    """A sign-in brings the marker in line with what is still missing, from a fresh read of the token: anything that
    came back is forgotten, so losing it again is announced. Never adds to it (only a delivered notice does), and
    leaves it alone if the connectors couldn't be checked. Never raises."""
    try:
        with token_lock("notice"):
            fresh = scopes_payload()
            if not fresh["connectors_checked"]:
                return
            announced = _marker()
            now_missing = announced & set(fresh["missing_scopes"])
            if now_missing != announced:
                _set_marker(now_missing)
    except Exception:  # noqa: BLE001
        pass


def _announce_talk(text, source_id):
    """Put one talk item in Rivia's queue. True if it went in. Never raises."""
    try:
        import rivia_routines as routines
        import rivia_speak as speak
        con = routines._open_rw()
        try:
            speak.enqueue(text[:120], "google permissions", "reminder", source_id, con=con)
        finally:
            con.close()
        return True
    except Exception:  # noqa: BLE001
        return False


def maybe_announce_missing_permissions(missing_groups, now=None):
    """Once per loss, not every night: a talk item and a notification naming the connectors that lost permission.
    missing_groups is rivia_google.missing_permissions_for(...) (connector groups; the base set has its own daily
    notice); an empty list means everything is granted. Announces again only when the missing set grows (compared with
    the last set seen, so a partial restore followed by a new loss counts as growth), or after it was fully restored and
    lost again. The marker is written only after the talk item or the notification really went out, and the lock makes
    two checks at once announce once. Never raises."""
    groups = [g for g in (missing_groups or []) if g.get("connector") != BASE_GROUP]
    missing = {x for g in groups for x in g["scopes"]}
    try:
        with token_lock("notice"):
            announced = _marker()
            if missing <= announced:
                if missing != announced:   # part of it (or all of it) came back: remember the smaller set
                    _set_marker(missing)
                return {"announced": False, "reason": "already_announced" if missing else "nothing_missing"}
            text = permission_notice_text(groups)
            talk = _announce_talk(text, "perm:%d" % int((now or datetime.now(TZ)).timestamp()))
            sent = post_termux_notification(text)
            delivered = bool(talk or sent.get("ok"))
            fresh = scopes_payload()      # delivery can be slow: write the marker from a fresh read, not the old one
            if delivered and fresh["connectors_checked"]:
                _set_marker(missing & set(fresh["missing_scopes"]))
            return {"announced": delivered, "reason": "recorded" if delivered else "not_delivered", "text": text,
                    "talk": talk, "notified": bool(sent.get("ok"))}
    except Exception:  # noqa: BLE001
        return {"announced": False, "reason": "error"}


def _store():
    import rivia_store
    return rivia_store


# The backup's and the sign-in check's own notes (which Drive file is which, content hashes, folder ids, the day
# the sign-in check last ran). They have lived in backup-state.db since Dec 2026 (scheduler.db was retired Dec 7).
STATE_DB = "backup-state"


def _state_db():
    """backup-state.db (created on first open)."""
    return _store().connect(STATE_DB, "")


def state_meta_readonly(key):
    """One note from backup-state.db without creating it (the Hub page's last-backup time); None if missing."""
    import sqlite3
    path = _store().db_path(STATE_DB)
    if not os.path.exists(path):
        return None
    try:
        con = sqlite3.connect("file:%s?mode=ro" % path, uri=True, timeout=10)
        try:
            row = con.execute("select value from meta where key=?", (key,)).fetchone()
            return row[0] if row else None
        finally:
            con.close()
    except sqlite3.Error:
        return None


def _meta_get(key):
    try:
        con = _state_db()
        try:
            return _store().get_meta(con, key)
        finally:
            con.close()
    except Exception:  # noqa: BLE001
        return None


def _meta_set(key, value):
    con = _state_db()
    try:
        _store().set_meta(con, key, value)
    finally:
        con.close()


def last_signin_check_day():
    return _meta_get(CHECK_DAY_KEY)


def mark_signin_check_ran(day):
    try:
        _meta_set(CHECK_DAY_KEY, day)
    except Exception:  # noqa: BLE001
        print("rivia: could not record sign-in check day; continuing.", file=sys.stderr)


def signin_check_at_hm():
    """Sign-in check time: RIVIA_SIGNIN_CHECK_TIME, else 05:30 (scheduling's auto_write_time went with it, Dec 6)."""
    raw = (os.environ.get("RIVIA_SIGNIN_CHECK_TIME") or "05:30").strip()
    try:
        h, m = raw.split(":")
        h, m = int(h), int(m)
        if not (0 <= h <= 23 and 0 <= m <= 59):
            raise ValueError(raw)
        return h, m
    except ValueError:
        return DEFAULT_CHECK_HOUR, DEFAULT_CHECK_MINUTE


def signin_check_due(now, last_ran_day=None, check_hour=None, check_minute=None):
    """True if now is at or after today's 05:30 ET and today's run was missed."""
    if now.tzinfo is None:
        now = now.replace(tzinfo=TZ)
    now = now.astimezone(TZ)
    if check_hour is None or check_minute is None:
        check_hour, check_minute = signin_check_at_hm()
    cutoff = now.replace(hour=check_hour, minute=check_minute, second=0, microsecond=0)
    if now < cutoff:
        return False
    last = last_ran_day if last_ran_day is not None else last_signin_check_day()
    return last != now.date().isoformat()


def server_backup_enabled():
    """Jordan, Dec 5 2026: "id like for agy to run this automatically at 530 am as a replacement for server back up".
    The daily Drive backup is done by Antigravity (~/bin/rivia-agy-backup, started by termux-job-scheduler), outside
    the server: the server's own 05:30 run uploaded on the event loop and stalled it every morning (health check
    timeouts Nov 30 and Dec 2; on Dec 5, about 200 .bak copies got the server restarted by the watchdog). Off unless
    RIVIA_SERVER_BACKUP=1. `rivia sched backup` (what Antigravity runs) is unchanged."""
    return os.environ.get("RIVIA_SERVER_BACKUP", "0").strip().lower() in ("1", "true", "on", "yes")


def signin_check_enabled():
    return os.environ.get("RIVIA_SIGNIN_CHECK", "1").strip().lower() not in ("0", "false", "off", "no")


def plan_window(first_day, last_day, *, before=2, after=2):
    start = first_day - timedelta(days=before)
    end = last_day + timedelta(days=after + 1)
    tmin = datetime(start.year, start.month, start.day, 0, 0, 0, tzinfo=TZ).isoformat()
    tmax = datetime(end.year, end.month, end.day, 0, 0, 0, tzinfo=TZ).isoformat()
    return tmin, tmax


def _fill_permissions(out, scopes):
    out["scopes"] = scopes["scopes"]
    out["scopes_complete"] = scopes["scopes_complete"]
    for k in ("missing_permissions", "missing_scopes", "needed_scopes", "connectors_checked"):
        out[k] = scopes[k]
    if "note" in scopes:
        out["note"] = scopes["note"]


def run_signin_check(now=None, *, mark_ran=True):
    """Read the calendar just enough to refresh the token. Never writes.

    On calendar_login_expired or any token/refresh error, notify via
    termux-notification at most once per New York day (existing meta
    record). Never raises; missing termux-notification is logged and ignored.
    """
    now = now or datetime.now(TZ)
    if now.tzinfo is None:
        now = now.replace(tzinfo=TZ)
    now = now.astimezone(TZ)
    today = now.date()
    out = {"ok": True, "day": today.isoformat(), "notified": False, "written": False}
    checked = False
    try:
        tmin, tmax = plan_window(today, today, before=0, after=0)
        list_events_between(tmin, tmax)
        scopes = scopes_payload()
        status = clock_status()
        status.update(scopes)
        out["status"] = status
        _fill_permissions(out, scopes)
        base_missing = [g for g in scopes["missing_permissions"] if g["connector"] == BASE_GROUP]
        other_missing = [g for g in scopes["missing_permissions"] if g["connector"] != BASE_GROUP]
        if scopes["scopes_complete"]:
            out["message"] = "Google sign-in is valid."
            out["needs_relogin"] = False
            maybe_announce_missing_permissions([], now=now)   # restored: the next loss is announced afresh
        elif not scopes["connectors_checked"] and not scopes["needs_relogin"]:
            out["needs_relogin"] = False
            out["message"] = "Google sign-in is valid, but I couldn't check connectors."
        else:
            out["needs_relogin"] = True
            if base_missing:
                out["message"] = (
                    "Google sign-in is valid for calendar reads, but is missing "
                    "the Drive backup scope. Run: rivia sched google-login"
                )
                rec = maybe_notify_missing_scopes(now=now)
                out["notified"] = bool(rec.get("notified"))
            else:
                out["message"] = "Google sign-in is valid, but " + permission_notice_text(other_missing)
        if other_missing and scopes["connectors_checked"]:
            ann = maybe_announce_missing_permissions(other_missing, now=now)
            out["permission_notice"] = bool(ann.get("announced"))
            out["notified"] = bool(out["notified"] or ann.get("notified"))
        checked = True
    except GcalError as e:
        rec = maybe_notify_signin_expired(e, now=now)
        out["ok"] = False
        out["error"] = {"code": e.code, "msg": str(e), "step": e.step}
        out["notified"] = bool(rec.get("notified"))
        status = clock_status()
        scopes = scopes_payload()
        status.update(scopes)
        out["status"] = status
        _fill_permissions(out, scopes)   # a failed calendar request or a missing token doesn't hide what is missing
        if not is_auth_failure(e) and scopes["scopes"] and scopes["connectors_checked"]:
            other = [g for g in scopes["missing_permissions"] if g["connector"] != BASE_GROUP]
            if other:
                ann = maybe_announce_missing_permissions(other, now=now)
                out["permission_notice"] = bool(ann.get("announced"))
        checked = True
    except Exception as e:  # noqa: BLE001
        print("rivia: sign-in check failed (%s); continuing." % type(e).__name__, file=sys.stderr)
        out["ok"] = False
        out["error"] = {"code": "internal", "msg": type(e).__name__, "step": "calendar"}
    if mark_ran and checked:
        mark_signin_check_ran(today.isoformat())
    return out


async def signin_check_loop(*, get_now=None, sleep=None, interval_s=None):
    """G1-style timer: check once a minute, catch up on start if today's
    05:30 ET run was missed (tablet was off). Cancelled on server shutdown.
    """
    get_now = get_now or (lambda: datetime.now(TZ))
    sleep = sleep or asyncio.sleep
    if interval_s is None:
        interval_s = DEFAULT_CHECK_INTERVAL_S
    while True:
        try:
            now = get_now()
            # Refactor piece 2 (Dec 6): scheduling's morning tick and evening refresh are gone; the sign-in check
            # runs on its own
            if signin_check_due(now):
                try:
                    await asyncio.to_thread(run_signin_check, now=now, mark_ran=True)  # network and notices off the loop
                except Exception as e:  # noqa: BLE001
                    print("rivia: sign-in check failed (%s); continuing." % type(e).__name__,
                          file=sys.stderr)
                if server_backup_enabled():   # off: Antigravity does the daily backup (Dec 5)
                    try:
                        run_drive_backup()
                    except Exception as e:  # noqa: BLE001
                        print("rivia: daily Drive backup failed (%s); continuing." % type(e).__name__,
                              file=sys.stderr)
            try:
                # Emotion spec Step 2.8: weekly Gemini drift check (off unless RIVIA_DRIFT_WEEKLY=1).
                # No Gemini calls; at most one notification. The network reads (4 small GitHub
                # files and one docs page, 30 s timeout each) run in a thread so the server keeps
                # answering while they wait.
                import rivia_drift_weekly as drift_weekly
                import rivia_toggles as toggles   # 2.8's switch (off by default) and RIVIA_DRIFT_WEEKLY must both allow it
                if drift_weekly.enabled() and toggles.runs("l2.8") and drift_weekly.weekly_due(now):
                    await asyncio.to_thread(drift_weekly.run_weekly, now)
            except Exception as e:  # noqa: BLE001
                print("rivia: drift check failed (%s); continuing." % type(e).__name__,
                      file=sys.stderr)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            print("rivia: sign-in check failed (%s); continuing." % type(e).__name__,
                  file=sys.stderr)
        await sleep(interval_s)


def list_events_between(time_min, time_max):
    """Read primary events in [time_min, time_max). time_* are RFC3339 strings."""
    token, tokens = access_token()
    items = []
    page = None
    retried_auth = False
    while True:
        q = {
            "timeMin": time_min,
            "timeMax": time_max,
            "singleEvents": "true",
            "orderBy": "startTime",
        }
        if page:
            q["pageToken"] = page
        url = events_url() + "?" + urllib.parse.urlencode(q)
        status, _, body = http_request(
            "GET", url,
            headers={"Authorization": "Bearer " + token, "Accept": "application/json"},
        )
        if status == 401 and not retried_auth:
            retried_auth = True
            tokens = refresh_access(tokens)
            token = tokens["access_token"]
            continue
        if status in (401, 403):
            try:
                data = json.loads(body.decode()) if body else {}
            except ValueError:
                data = {}
            err = (data.get("error") or {})
            reason = ""
            if isinstance(err, dict):
                reasons = err.get("errors") or []
                reason = (reasons[0] or {}).get("reason") if reasons else err.get("status") or ""
            if status == 401:
                raise GcalError("calendar_login_expired", FIX_LOGIN)
            raise GcalError("calendar_http", "Google Calendar refused the request (%s)." % (reason or status))
        if status != 200:
            raise GcalError("calendar_http", "Google Calendar returned HTTP %s." % status)
        data = json.loads(body.decode())
        items.extend(data.get("items") or [])
        page = data.get("nextPageToken")
        if not page:
            break
    events = []
    for item in items:
        ev = norm_google_event(item)
        if ev:
            events.append(ev)
    return events


def list_events(day: date):
    time_min, time_max = day_window(day)
    return list_events_between(time_min, time_max)


def _multipart_related(metadata, raw, mime):
    boundary = "rivia_" + secrets.token_hex(16)
    meta = json.dumps(metadata).encode("utf-8")
    chunks = [
        b"--" + boundary.encode("ascii") + b"\r\n",
        b"Content-Type: application/json; charset=UTF-8\r\n\r\n",
        meta + b"\r\n",
        b"--" + boundary.encode("ascii") + b"\r\n",
        ("Content-Type: %s\r\n\r\n" % mime).encode("ascii"),
        raw,
        b"\r\n--" + boundary.encode("ascii") + b"--\r\n",
    ]
    return b"".join(chunks), "multipart/related; boundary=%s" % boundary


def upload_drive_file(path, *, name, file_id=None, token=None, parents=None, raw=None, mime=None):
    """Create or update one Drive backup file with drive.file (multipart, urllib). parents (new files
    only) puts a new file in a folder; raw uploads those bytes instead of reading path; mime (default
    application/octet-stream) is the file's type, e.g. text/markdown for RESTORE.md."""
    if token is None:
        token, _ = access_token()
    mime = mime or DRIVE_BACKUP_MIME
    if raw is None:
        with open(path, "rb") as f:
            raw = f.read()
    meta = {"name": name, "mimeType": mime}
    if parents and not file_id:
        meta["parents"] = list(parents)
    body, content_type = _multipart_related(meta, raw, mime)
    if file_id:
        url = "%s/%s?uploadType=multipart" % (
            drive_upload_url(), urllib.parse.quote(str(file_id), safe=""))
        method = "PATCH"
    else:
        url = "%s?uploadType=multipart" % drive_upload_url()
        method = "POST"
    status, _, resp = http_request(method, url, headers={
        "Authorization": "Bearer " + token,
        "Content-Type": content_type,
    }, data=body)
    if status in (401, 403):
        raise GcalError("needs_relogin", FIX_RELOGIN, step="auth")
    if status not in (200, 201):
        snippet = (resp or b"")[:200]
        try:
            snippet = snippet.decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            snippet = repr(snippet)
        raise GcalError("drive_http",
                        "Google Drive upload failed: HTTP %s %s" % (status, snippet),
                        step="drive")
    try:
        data = json.loads(resp.decode())
    except ValueError:
        raise GcalError("drive_http", "Google Drive upload returned a non-JSON body.", step="drive")
    if not data.get("id"):
        raise GcalError("drive_http", "Google Drive upload did not return a file id.", step="drive")
    return data


# Drive backup (core split): each part's DB goes to its own Drive file. A DB is uploaded when
# its content changed since its last upload (a hash of its rows; the backup's own bookkeeping
# rows, meta keys drive_*, are left out so recording an upload never causes another one).
ADAPTIVE_DIR = ".adaptive"
ADAPTIVE_DBS = {
    "adaptive": "state.sqlite",
    "adaptive-mask": "mask.sqlite",
}
BACKUP_DBS = ("core", "emotion", "body", "auth", "adaptive", "adaptive-mask", "plugins")
# Removed with Zones and scheduling (Dec 2026): never backed up again, even if a file is still around, and never sent
# to the History Ledger as .bak copies (Jordan: no Ledger archive of scheduling or places data). Their last Drive
# copies (rivia-places.db, rivia-scheduler.db, rivia-approvals.db, rivia-mailbox.db) stay exactly as they are.
# mailbox = the old bot door's ticket store, retired Dec 10 2026.
RETIRED_DBS = ("places", "scheduler", "approvals", "mailbox")
# Removed connectors: neither their DBs nor their .bak* copies are backed up again.
# Their last Drive copies stay as they are (never deleted in Drive).
RETIRED_APPS = ()
DRIVE_NAMES = {"core": "rivia-core.db",
               "emotion": "rivia-emotion.db", "body": "rivia-body.db", "auth": "rivia-auth.db",
               "adaptive": "rivia-adaptive.db", "adaptive-mask": "rivia-adaptive-mask.db",
               "code": "rivia-code.tar.gz", "secrets": "rivia-secrets.tar.gz", "logs": "rivia-logs.tar.gz",
               "app": "rivia-app.tar.gz", "embed-model": "rivia-embed-model.gguf", "restore": "RESTORE.md"}
# Full backup (Jordan, Nov 23: "include everything, secrets too ... and the .bak-* copies"): every .db,
# the code folder and config, the secrets (.env, tokens, keys, tunnel credentials) in their own archive,
# and the logs. Older versions are never overwritten or deleted: before a Drive file is updated, its
# current version is copied into the "Rivia (History Ledger)" folder, and every .bak* copy goes there once.
ARCHIVES = ("code", "secrets", "logs", "app")
# Dec 5 (Jordan: the Rivia folder holds everything Rivia needs on a new device): the code archive also carries the
# tablet scripts in ~/bin (home-bin/) and the installed package list (setup/packages.txt); rivia-app.tar.gz is the
# Android app's source (its tracked and new files, as git sees them); the embedding model memory uses goes up as its
# own file when it changes; RESTORE.md says how to start Rivia from these files.
EXTRA_FILES = ("embed-model", "restore")
HEAVY = ("app", "embed-model", "restore", "images")  # left out of the light backup
NOT_BACKED_UP = (
    "~/models chat models (Hermes and Qwen coder, about 4.6 GB; your coder tools use them, Rivia does not)",
    "the Android app's build output, .gradle, local.properties and git history (the history is on GitHub)",
    "~/rivia/backup (the local snapshots this backup makes)",
    "~/rivia/g2audio (about 400 MB of Android app files, not Rivia data)",
    "__pycache__ (compiled Python, rebuilt on start)",
    "*.pid, *.db-wal and *.db-shm (live run files; each .db is copied whole with sqlite's backup API)",
    "~/rivia/today.db (the day log: Jordan's raw messages, kept one day until the nightly dream; Dec 3)",
    "~/rivia/checkin_proof.db (Jordan's check-in quotations, kept for up to 14 days)",
    "~/rivia/dream_archive (the 3-night safety copies of cleared day logs; Dec 3)",
    "~/rivia/context (sensing history: phone state, places, Wi-Fi, motion; Dec 19)",
    "notifications/lines.db under ~/rivia/connectors or ~/rivia/apps (private notification text)",
    "~/rivia/backup-state.db (the backup's own notes on which Drive file is which; a new device starts them fresh)",
)
# Memory spec (Jordan, Dec 3: "Yes"): the day log holds his raw words for one day and must really be gone once the
# dream clears it, so it never goes to Drive, the History Ledger, the local snapshots or the .bak* copies. This
# narrows Nov 23's "include everything" for these files only.
PRIVATE_DBS = ("today", "checkin_proof")
PRIVATE_DIRS = ("dream_archive", "context")


def _private_file(name):
    """Private DBs and their copies and SQLite sidecar files."""
    return any(name.startswith(d + ".db") for d in PRIVATE_DBS)


RETIRED_CODE = ("rivia_sched", "rivia_planner", "rivia_places", "rivia_settings", "rivia_approvals")


def _retired_file(name):
    """A retired DB, places.json, or a removed scheduling/places module, and any copy of one (places.db.bak-*,
    rivia_sched.py.bak-*, rivia_planner_tests.py.bak-*): never sent to the History Ledger."""
    return (any(name.startswith(d + ".db") for d in RETIRED_DBS) or name.startswith("places.json")
            or any(name.startswith(m + ".py") or name.startswith(m + "_") for m in RETIRED_CODE))
_SECRET_FILE = re.compile(r"(token|secret|credential|\.env$|\.pem$|\.key$|\.jks$|\.keystore$|\.p12$)", re.I)
_APP_FOLDER_RE = re.compile(r"^[a-z0-9_]{2,24}$")
_APP_DB_FILE_RE = re.compile(r"^[a-z0-9_]{1,40}\.db$")


def _parse_app_db(name):
    """Return (app_name, db_stem) for an app DB backup key ('app/<app>/<db>'), or None."""
    if isinstance(name, str) and name.startswith("app/"):
        parts = name.split("/")
        if len(parts) == 3 and parts[1] and parts[2]:
            return parts[1], parts[2]
    return None


def _connector_data_dir(name):
    root = _store().rivia_dir()
    folder = os.path.join(root, "connectors", name)
    return folder if os.path.isdir(folder) else os.path.join(root, "apps", name)


def _connector_data_folders():
    root = _store().rivia_dir()
    names = set()
    for layout in ("connectors", "apps"):
        try:
            names.update(os.listdir(os.path.join(root, layout)))
        except OSError:
            continue
    for name in sorted(names):
        if name not in RETIRED_APPS and name not in PRIVATE_DIRS:
            yield name, _connector_data_dir(name)


def _private_connector_file(name, filename):
    return _private_file(filename) or (name == "notifications" and filename.startswith("lines.db"))


def _scan_app_dbs():
    """Return (keys, skipped_invalid_count) for valid *.db files directly in each connector data folder.
    Only connector folders matching ^[a-z0-9_]{2,24}$ and DB files matching ^[a-z0-9_]{1,40}\\.db$ are included;
    anything else (other than RETIRED_APPS and private/state names) is skipped silently and counted."""
    out = []
    skipped = 0
    for app_name, app_folder in _connector_data_folders():
        if not _APP_FOLDER_RE.match(app_name) or not os.path.isdir(app_folder) or os.path.islink(app_folder):
            skipped += 1
            continue
        try:
            files = sorted(os.listdir(app_folder))
        except OSError:
            continue
        for f in files:
            full = os.path.join(app_folder, f)
            if ".bak" in f or f.endswith(("-wal", "-shm", "-journal")):
                continue
            if not f.lower().endswith(".db"):
                continue
            stem = f[:-3]
            if stem == STATE_DB or _private_connector_file(app_name, f):
                continue
            if not _APP_DB_FILE_RE.match(f) or not os.path.isfile(full) or os.path.islink(full):
                skipped += 1
                continue
            out.append("app/%s/%s" % (app_name, stem))
    return out, skipped


def _app_db_names():
    """Backup keys ('app/<name>/<db>') for valid *.db files directly in each connector data folder."""
    return _scan_app_dbs()[0]


def _adaptive_ready(path):
    """True when an adaptive store file exists as a regular file (no symlink or hardlink) inside a
    non-symlink .adaptive folder. Never creates the folder or file."""
    folder = os.path.dirname(path)
    if os.path.islink(folder) or not os.path.isdir(folder):
        return False
    if os.path.islink(path) or not os.path.isfile(path):
        return False
    if any(os.path.islink(path + suf) for suf in ("-wal", "-shm", "-journal")):
        return False
    try:
        return os.lstat(path).st_nlink == 1
    except OSError:
        return False


def _top_backup_names():
    """Top-level DBs to back up: the known parts (including adaptive stores), plus any other
    non-private/non-retired .db in ~/rivia."""
    names = list(BACKUP_DBS)
    try:
        for f in sorted(os.listdir(_store().rivia_dir())):
            if f.endswith(".db") and f[:-3] not in names and not _private_file(f) and f[:-3] != STATE_DB \
                    and f[:-3] not in RETIRED_DBS:
                names.append(f[:-3])
    except OSError:
        pass
    return names


def _backup_names():
    """The DBs to back up: the known parts, any other .db in ~/rivia, then each app's DBs."""
    return _top_backup_names() + _app_db_names()


def _drive_name(name):
    app_db = _parse_app_db(name)
    if app_db:
        return "rivia-app-%s-%s.db" % app_db
    return DRIVE_NAMES.get(name) or "rivia-%s.db" % name


def _db_path(name):
    if name == "auth":
        import rivia_auth
        return rivia_auth.DB_PATH
    if name in ADAPTIVE_DBS:
        return os.path.join(_store().rivia_dir(), ADAPTIVE_DIR, ADAPTIVE_DBS[name])
    app_db = _parse_app_db(name)
    if app_db:
        return os.path.join(_connector_data_dir(app_db[0]), app_db[1] + ".db")
    return os.path.join(_store().rivia_dir(), name + ".db")


def _open_part_db(name):
    """The DB to back up, or None when its file is gone or refused (a missing DB is never created)."""
    path = _db_path(name)
    if _private_file(os.path.basename(path)):
        return None
    if name in ADAPTIVE_DBS:
        if not _adaptive_ready(path):
            return None
    elif not os.path.exists(path):
        return None
    if name != "core":
        # Read-only: a backup must not change emotion.db, body.db, auth.db, adaptive stores or any other DB.
        import sqlite3
        return sqlite3.connect("file:%s?mode=ro" % urllib.parse.quote(path, safe="/:"), uri=True, timeout=10)
    import rivia_tools
    return rivia_tools.open_db()


def _content_hash(con):
    h = hashlib.sha256()
    for line in con.iterdump():
        if line.startswith("INSERT INTO \"meta\" VALUES('drive_"):
            continue
        h.update(line.encode("utf-8"))
        h.update(b"\n")
    return h.hexdigest()


def _snapshot(con, name):
    """A consistent copy of one DB in ~/rivia/backup/, even if a write is in progress."""
    import sqlite3
    folder = os.path.join(_store().rivia_dir(), "backup")
    os.makedirs(folder, exist_ok=True)
    app_db = _parse_app_db(name)
    snap_name = ("app-%s-%s" % app_db) if app_db else name
    path = os.path.join(folder, snap_name + ".db")
    tmp = path + ".tmp"
    if os.path.exists(tmp):
        os.remove(tmp)
    dst = sqlite3.connect(tmp)
    con.backup(dst)
    dst.close()
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    return path


def _code_dir():
    """The code folder's top ($RIVIA_CODE_DIR, else rivia_paths.CODE_ROOT): the code archive covers all of it,
    the module folders (core/, doors/, body/, mind/, memory/) included."""
    import rivia_paths
    return os.environ.get("RIVIA_CODE_DIR") or rivia_paths.CODE_ROOT


# The module folders under the code folder (reorganize, step 2). bak_items() looks in each for .bak copies.
CODE_FOLDERS = ("core", "doors", "body", "mind", "memory")


def _cloudflared_dir():
    return os.environ.get("RIVIA_CLOUDFLARED_DIR") or os.path.expanduser("~/.cloudflared")


def _app_dir():
    """The Android app's git checkout."""
    return os.environ.get("RIVIA_APP_DIR") or os.path.expanduser("~/rivia-app-work/RIVIA-Official-App-")


def _bin_dir():
    """The tablet scripts (rivia-recover, rivia-agy-backup, ...)."""
    return os.environ.get("RIVIA_BIN_DIR") or os.path.expanduser("~/bin")


def _embed_model_path():
    return os.path.expanduser(os.environ.get("RIVIA_EMBED_MODEL", "~/models/embed/bge-small-en-v1.5-q8_0.gguf"))


_APP_SKIP_DIRS = {".git", "build", ".gradle", "node_modules", ".cxx", ".idea", "__pycache__"}


def _run_quiet(args, cwd=None):
    """A short command's stdout, or None when it is missing or fails."""
    import subprocess
    try:
        r = subprocess.run(args, cwd=cwd, capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout if r.returncode == 0 else None


def _app_files(skip_secret=False, only_secret=False):
    """(arc path, bytes) for the app source: the files git tracks plus new ones it does not ignore, so build
    output, .gradle and local.properties stay out. Without git, a walk that skips the same folders."""
    folder = _app_dir()
    if not os.path.isdir(folder):
        return []
    rels = None
    listed = _run_quiet(["git", "-C", folder, "ls-files", "-co", "--exclude-standard", "-z"])
    if listed is not None:
        rels = sorted({r for r in listed.decode("utf-8", "replace").split("\0") if r})
    else:
        rels = []
        for root, dirs, files in os.walk(folder):
            dirs[:] = sorted(d for d in dirs if d not in _APP_SKIP_DIRS)
            rels += [os.path.relpath(os.path.join(root, f), folder) for f in files]
        rels.sort()
    out = []
    for rel in rels:
        f = os.path.basename(rel)
        full = os.path.join(folder, rel)
        secret = bool(_SECRET_FILE.search(f))
        if ".bak" in f or f == "local.properties" or f.endswith(".pyc") or os.path.islink(full) \
                or _private_file(f) or not os.path.isfile(full) or (skip_secret and secret) or (only_secret and not secret):
            continue
        data = _read_file(full)
        if data is not None:
            out.append(("app/" + rel, data))
    return out


def _app_git_state():
    """Which branch and commit the app source is at, so a restore can match it on GitHub (no credentials)."""
    folder = _app_dir()
    if not os.path.isdir(os.path.join(folder, ".git")):
        return None
    lines = []
    for label, args in (("branch", ["rev-parse", "--abbrev-ref", "HEAD"]), ("commit", ["rev-parse", "HEAD"]),
                        ("remote", ["remote", "get-url", "origin"])):
        val = _run_quiet(["git", "-C", folder] + args)
        val = (val or b"").decode("utf-8", "replace").strip()
        if label == "remote":
            val = re.sub(r"//[^/@]+@", "//", val)
        lines.append("%s: %s" % (label, val or "unknown"))
    return ("\n".join(lines) + "\n").encode("utf-8")


def _packages_text():
    """What to reinstall on a new device: the Python packages Rivia runs with and the Termux packages."""
    try:
        from importlib import metadata
        py = sorted({"%s==%s" % (d.metadata["Name"], d.version) for d in metadata.distributions()
                     if d.metadata["Name"]}, key=str.lower)
    except Exception:  # noqa: BLE001
        py = []
    deb = _run_quiet(["dpkg-query", "-W", "-f", "${Package} ${Version}\\n"])
    deb = sorted((deb or b"").decode("utf-8", "replace").splitlines())
    return ("# Python packages (pip install these into the venv)\n%s\n\n"
            "# Termux packages (pkg install; the ones Rivia needs are python, sqlite, llama-cpp, cloudflared)\n%s\n"
            % ("\n".join(py) or "(could not list)", "\n".join(deb) or "(could not list)")).encode("utf-8")


def restore_text():
    """RESTORE.md: how to start Rivia on a new device from the files in the Rivia (Live) folder. No dates or
    counts in it, so it only changes (and only goes to Drive again) when the steps change."""
    dbs = ", ".join(_drive_name(n) for n in _backup_names())
    return """# Restore Rivia on a new device

Everything needed is in the **Rivia (Live) [Rivia-managed]** folder in Google Drive. Rivia's daily
backup keeps these files up to date. Older versions are in **Rivia (History Ledger) [Rivia-managed]**.

## What's here
- `rivia-code.tar.gz`: the server code (`code/`), the tunnel config (`config/`),
  the app's settings and edit logs (`state/`), the tablet scripts from ~/bin (`home-bin/`) and the
  package list (`setup/packages.txt`).
- `rivia-secrets.tar.gz`: .env, sign-in tokens, keys, tunnel credentials and the app's signing key.
- `rivia-app.tar.gz`: the Android app's source (`app/`, with `app/GIT-STATE.txt` naming its GitHub
  branch and commit).
- `rivia-logs.tar.gz`: the logs.
- `rivia-embed-model.gguf`: the embedding model memory uses.
- `images [Rivia-managed]/`: photos and screenshots Jordan sent, one file each, named `<day>_<sha256>.jpg`.
- The databases, one file each: %s.
- Connector databases: one file each, named `rivia-app-<connector>-<db>.db`.

## Not included
%s

## Steps (Termux on Android)
1. `pkg install python sqlite llama-cpp cloudflared git`; see `setup/packages.txt` for the full list.
2. Unpack `rivia-code.tar.gz`. Put `code/` in the Rivia code folder (on the tablet,
   /storage/emulated/0/rivia), `home-bin/` in ~/bin, `config/cloudflared-config.yml` in
   ~/.cloudflared/config.yml, and `state/*` in ~/rivia.
3. Unpack `rivia-secrets.tar.gz`: `secrets/rivia-dotdir/` goes to ~/.rivia, `secrets/cloudflared/`
   to ~/.cloudflared and `secrets/rivia-data/` to ~/rivia. Keep these files private (chmod 600).
4. Copy each `rivia-<name>.db` to ~/rivia/<name>.db (`rivia-auth.db` goes where RIVIA_DB in .env points;
   `rivia-adaptive.db` goes to ~/rivia/.adaptive/state.sqlite and `rivia-adaptive-mask.db` goes to
   ~/rivia/.adaptive/mask.sqlite, folder chmod 700, files chmod 600),
   and each `rivia-app-<connector>-<db>.db` to ~/rivia/connectors/<connector>/<db>.db (folder chmod 700, file chmod 600).
5. Put `rivia-embed-model.gguf` at ~/models/embed/bge-small-en-v1.5-q8_0.gguf, and each
   `images [Rivia-managed]/<day>_<sha256>.jpg` at ~/rivia/images/<day>/<sha256>.jpg.
6. Make the venv: `python -m venv ~/rivia-venv`, then pip install the Python list from
   `setup/packages.txt`.
7. Start it: `bash rivia.sh start` from the code folder, then `bash rivia.sh test`.
8. Daily backup: `termux-job-scheduler --job-id 4501 --period-ms 900000 --persisted true
   --script ~/bin/rivia-agy-backup` (needs the Antigravity CLI, `agy`), and the root start-up hook
   from `code/ops/` in /data/adb/service.d/ on a rooted device.
9. The app: unpack `rivia-app.tar.gz` and build it, or check out the commit in `app/GIT-STATE.txt`.
""" % (dbs, "\n".join("- " + x for x in NOT_BACKED_UP))


def _files_under(folder, arc_prefix, skip_secret=False, only_secret=False):
    """(arc path, bytes) for the files under folder: no __pycache__, no .bak* copies (those go to the
    History Ledger), no symlinks. skip_secret / only_secret split token and key files out of the code."""
    out = []
    if not os.path.isdir(folder):
        return out
    for root, dirs, files in os.walk(folder):
        dirs[:] = sorted(d for d in dirs if d != "__pycache__" and ".bak" not in d)
        for f in sorted(files):
            full = os.path.join(root, f)
            secret = bool(_SECRET_FILE.search(f))
            if ".bak" in f or os.path.islink(full) or f.endswith(".pyc") or (skip_secret and secret) \
                    or _private_file(f) or (only_secret and not secret):
                continue
            try:
                with open(full, "rb") as fh:
                    out.append((arc_prefix + os.path.relpath(full, folder), fh.read()))
            except OSError:
                pass
    return out


def _read_file(path):
    try:
        with open(path, "rb") as fh:
            return fh.read()
    except OSError:
        return None


def archive_entries(kind):
    """Sorted (path in the archive, bytes) for "code", "secrets" or "logs"."""
    import rivia_auth
    import rivia_google
    rdir, dot, cf = _store().rivia_dir(), rivia_auth.dot_dir(), _cloudflared_dir()
    entries = []
    if kind == "code":
        entries += _files_under(_code_dir(), "code/", skip_secret=True)
        for arc, path in (("config/cloudflared-config.yml", os.path.join(cf, "config.yml")),):
            data = _read_file(path)
            if data is not None:
                entries.append((arc, data))
        # Settings and logs the app edits (Step 5's progress_overrides.json / progress_edits.jsonl, Step 6's
        # trust_*.json / trust_edits.jsonl, and any later ones): every top-level .json and .jsonl in ~/rivia.
        for f in sorted(os.listdir(rdir)) if os.path.isdir(rdir) else []:
            full = os.path.join(rdir, f)
            # places.json (Zones, removed Dec 2026) is places data: never archived.
            if f.endswith((".json", ".jsonl")) and f != "places.json" and ".bak" not in f and os.path.isfile(full):
                data = _read_file(full)
                if data is not None:
                    entries.append(("state/" + f, data))
        entries += _files_under(_bin_dir(), "home-bin/", skip_secret=True)
        entries.append(("setup/packages.txt", _packages_text()))
    elif kind == "app":
        entries += _app_files(skip_secret=True)
        if entries:
            state = _app_git_state()
            if state is not None:
                entries.append(("app/GIT-STATE.txt", state))
    elif kind == "secrets":
        for f in sorted(os.listdir(dot)) if os.path.isdir(dot) else []:
            full = os.path.join(dot, f)
            if ".bak" not in f and not _private_file(f) and os.path.isfile(full):
                data = _read_file(full)
                if data is not None:
                    entries.append(("secrets/rivia-dotdir/" + f, data))
        gtok = rivia_google.token_path()
        if not os.path.abspath(gtok).startswith(os.path.abspath(dot) + os.sep):
            data = _read_file(gtok)
            if data is not None:
                entries.append(("secrets/google_token.json", data))
        data = _read_file(os.path.join(rdir, "app-token.txt"))
        if data is not None:
            entries.append(("secrets/rivia-data/app-token.txt", data))
        entries += _files_under(_code_dir(), "secrets/code/", only_secret=True)
        for f in sorted(os.listdir(cf)) if os.path.isdir(cf) else []:
            full = os.path.join(cf, f)
            if ".bak" not in f and not _private_file(f) and os.path.isfile(full):
                data = _read_file(full)
                if data is not None:
                    entries.append(("secrets/cloudflared/" + f, data))
        entries += [("secrets/" + arc, data) for arc, data in _app_files(only_secret=True)]
        entries += _files_under(_bin_dir(), "secrets/home-bin/", only_secret=True)
    elif kind == "logs":
        entries += _files_under(os.path.join(rdir, "logs"), "logs/")
    entries.sort()
    return entries


def _entries_hash(entries):
    h = hashlib.sha256()
    for arc, data in entries:
        h.update(arc.encode("utf-8") + b"\0" + hashlib.sha256(data).digest())
    return h.hexdigest()


def _tar_gz(entries, path, manifest=None):
    import io
    import tarfile
    tmp = path + ".tmp"
    items = ([("MANIFEST.txt", manifest.encode("utf-8"))] if manifest else []) + list(entries)
    with tarfile.open(tmp, "w:gz") as tar:
        for arc, data in items:
            info = tarfile.TarInfo(arc)
            info.size = len(data)
            info.mtime = int(time.time())
            info.mode = 0o600
            tar.addfile(info, io.BytesIO(data))
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    return path


def _write_archive(kind, entries):
    folder = os.path.join(_store().rivia_dir(), "backup")
    os.makedirs(folder, exist_ok=True)
    manifest = "Rivia %s backup\n\nIncluded:\n%s\n\nNot backed up anywhere:\n%s\n" % (
        kind, "\n".join("  " + a for a, _ in entries), "\n".join("  " + x for x in NOT_BACKED_UP))
    return _tar_gz(entries, os.path.join(folder, kind + ".tar.gz"), manifest)


def _bak_items_with_counts():
    """Return (items, skipped_invalid_count) for every .bak* copy Rivia keeps.
    Includes ~/rivia, ~/.rivia, code root, code/tests, CODE_FOLDERS, tablet/connectors/<name>/ (code-apps-<name>),
    and connector data folders (app-<name>, enforcing the folder and DB filename rules)."""
    import rivia_auth
    out = []
    skipped = 0
    code = _code_dir()
    rdir = _store().rivia_dir()
    folders = [("data", rdir), ("dotdir", rivia_auth.dot_dir()),
               ("code", code), ("code-tests", os.path.join(code, "tests"))]
    folders += [("code-" + f, os.path.join(code, f)) for f in CODE_FOLDERS]
    code_connectors_root = os.path.join(code, "connectors")
    if not os.path.isdir(code_connectors_root):
        code_connectors_root = os.path.join(code, "apps")
    try:
        for app_name in sorted(os.listdir(code_connectors_root)):
            app_code_dir = os.path.join(code_connectors_root, app_name)
            if not os.path.isdir(app_code_dir):
                continue
            if app_name in RETIRED_APPS:
                continue
            if os.path.islink(app_code_dir) or not _APP_FOLDER_RE.match(app_name):
                skipped += 1
                continue
            folders.append(("code-apps-" + app_name, app_code_dir))
    except OSError:
        pass
    for label, folder in folders:
        try:
            names = sorted(os.listdir(folder))
        except OSError:
            continue
        for f in names:
            full = os.path.join(folder, f)
            if ".bak" in f and os.path.isfile(full) and not os.path.islink(full) and not _private_file(f) \
                    and not _retired_file(f):
                out.append(("%s/%s" % (label, f), "%s %s" % (label, f), full, False))
    for app_name, app_folder in _connector_data_folders():
        if not _APP_FOLDER_RE.match(app_name) or not os.path.isdir(app_folder) or os.path.islink(app_folder):
            continue
        label = "app-" + app_name
        try:
            names = sorted(os.listdir(app_folder))
        except OSError:
            continue
        for f in names:
            if ".bak" not in f or _private_connector_file(app_name, f) or _retired_file(f):
                continue
            full = os.path.join(app_folder, f)
            base = f.split(".bak", 1)[0]
            if not _APP_DB_FILE_RE.match(base) or not os.path.isfile(full) or os.path.islink(full):
                skipped += 1
                continue
            out.append(("%s/%s" % (label, f), "%s %s" % (label, f), full, False))
    parent = os.path.dirname(os.path.abspath(code))
    try:
        for f in sorted(os.listdir(parent)):
            full = os.path.join(parent, f)
            if f.startswith(os.path.basename(os.path.abspath(code)) + ".bak") and os.path.isdir(full):
                out.append(("shared/%s" % f, "shared %s.tar.gz" % f, full, True))
    except OSError:
        pass
    return out, skipped


def bak_items():
    """Every .bak* copy Rivia keeps, as (key, Drive name, path, is_folder): files in ~/rivia, ~/.rivia,
    connector data folders (app-<name>, skipping RETIRED_APPS), tablet/connectors/<name>/ (code-apps-<name>),
    the code folder (its tests/ and each module folder: code-core, code-doors, ...), and the old rivia.bak-*
    code folders next to the code folder."""
    return _bak_items_with_counts()[0]


def _drive_api(method, url, token, payload=None):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Authorization": "Bearer " + token}
    if data is not None:
        headers["Content-Type"] = "application/json; charset=UTF-8"
    status, _, resp = http_request(method, url, headers=headers, data=data)
    try:
        obj = json.loads((resp or b"{}").decode() or "{}")
    except ValueError:
        obj = {}
    return status, obj


def _ledger_folder(scon, token):
    """The "Rivia (History Ledger) [Rivia-managed]" folder's id, created once (at the top of My Drive; Jordan
    moves it into his Rivia folder, and Rivia keeps using it by id)."""
    return _managed_folder(scon, token, "drive_ledger_folder_id", LEDGER_FOLDER_NAME, LEDGER_FOLDER_NOTE,
                           "the History Ledger")


def _live_folder(scon, token):
    """The "Rivia (Live) [Rivia-managed]" folder's id: where every file Rivia keeps up to date lives."""
    return _managed_folder(scon, token, "drive_live_folder_id", LIVE_FOLDER_NAME, LIVE_FOLDER_NOTE, "the Live")


def _managed_folder(scon, token, key, name, note, label, parents=None):
    """A folder Rivia made and edits, by its stored id; created once if missing or trashed. Its name and
    description carry the Rivia-managed mark (an older folder without it, such as the first History Ledger,
    is renamed to add it; only folders Rivia made are ever renamed)."""
    fid = _store().get_meta(scon, key)
    if fid:
        q = urllib.parse.quote(fid, safe="")
        st, obj = _drive_api("GET", "%s/%s?fields=id,trashed,name,description" % (drive_files_url(), q), token)
        if st == 200 and not obj.get("trashed"):
            if obj.get("name") != name or obj.get("description") != note:
                st2, _ = _drive_api("PATCH", "%s/%s?fields=id,name" % (drive_files_url(), q), token,
                                    {"name": name, "description": note})
                if st2 not in (200, 201):
                    print("rivia: could not mark %s folder as Rivia-managed (HTTP %s); continuing." % (label, st2),
                          file=sys.stderr)
            return fid
    body = {"name": name, "mimeType": DRIVE_FOLDER_MIME, "description": note}
    if parents:
        body["parents"] = list(parents)
    st, obj = _drive_api("POST", "%s?fields=id,name" % drive_files_url(), token, body)
    if st not in (200, 201) or not obj.get("id"):
        raise GcalError("drive_http", "Could not create %s folder: HTTP %s" % (label, st), step="drive")
    _store().set_meta(scon, key, obj["id"])
    return obj["id"]


def _images_folder(scon, token, live_id):
    """The "images [Rivia-managed]" folder inside the Live folder, made once."""
    return _managed_folder(scon, token, "drive_images_folder_id", IMAGES_FOLDER_NAME, IMAGES_FOLDER_NOTE,
                           "the images", parents=[live_id])


_IMAGE_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_IMAGE_FILE = re.compile(r"^[0-9a-f]{64}\.(jpg|jpeg|png|webp)$")
IMAGE_MIME = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "webp": "image/webp"}


def _images_dir():
    return os.environ.get("RIVIA_IMAGES_DIR") or os.path.join(_store().rivia_dir(), "images")


def image_items():
    """Every image Rivia keeps, as (key, Drive name, path): ~/rivia/images/<YYYY-MM-DD>/<sha256>.jpg. Images
    are written once and never change, so each goes to Drive once (by key) and never to the History Ledger."""
    out = []
    root = _images_dir()
    try:
        days = sorted(d for d in os.listdir(root) if _IMAGE_DAY.match(d))
    except OSError:
        return out
    for day in days:
        folder = os.path.join(root, day)
        if not os.path.isdir(folder) or os.path.islink(folder):
            continue
        for f in sorted(os.listdir(folder)):
            full = os.path.join(folder, f)
            if _IMAGE_FILE.match(f.lower()) and os.path.isfile(full) and not os.path.islink(full):
                out.append(("%s/%s" % (day, f), "%s_%s" % (day, f), full))
    return out


def _live_names(scon):
    """The backed-up names that already have a Drive file and belong in the Live folder."""
    names = list(_backup_names()) + list(ARCHIVES) + list(EXTRA_FILES)
    return [n for n in names if _drive_file_id(scon, n)]


def _moves_pending(scon):
    live = _store().get_meta(scon, "drive_live_folder_id")
    return any(not live or _store().get_meta(scon, "drive_live_parent." + n) != live for n in _live_names(scon))


def _move_into_live(scon, token, live_id, out):
    """Move each existing Drive file (made at the top of My Drive) into the Live folder, once. Same file id,
    so nothing changes for the backup; a move that fails is reported and tried again next run."""
    for name in _live_names(scon):
        if _store().get_meta(scon, "drive_live_parent." + name) == live_id:
            continue
        q = urllib.parse.quote(_drive_file_id(scon, name), safe="")
        st, obj = _drive_api("GET", "%s/%s?fields=id,parents" % (drive_files_url(), q), token)
        if st != 200:
            out.setdefault("not_moved", []).append({"name": _drive_name(name), "status": st})
            continue
        parents = [p for p in (obj.get("parents") or []) if p != live_id]
        if live_id not in (obj.get("parents") or []):
            url = "%s/%s?addParents=%s&fields=id,parents" % (drive_files_url(), q, urllib.parse.quote(live_id, safe=""))
            if parents:
                url += "&removeParents=" + urllib.parse.quote(",".join(parents), safe="")
            st, obj = _drive_api("PATCH", url, token, {})
            if st not in (200, 201):
                out.setdefault("not_moved", []).append({"name": _drive_name(name), "status": st})
                continue
            out.setdefault("moved", []).append(_drive_name(name))
        _store().set_meta(scon, "drive_live_parent." + name, live_id)


def _ledger_copy(file_id, name, ledger_id, token):
    """Copy the Drive file's current version into the History Ledger before it is replaced."""
    q = urllib.parse.quote(str(file_id), safe="")
    st, meta = _drive_api("GET", "%s/%s?fields=id,modifiedTime,size" % (drive_files_url(), q), token)
    if st == 404:
        return None  # nothing there to keep; the update below reports the missing file
    if st != 200:
        raise GcalError("drive_http", "Could not read %s before keeping a copy: HTTP %s" % (name, st), step="drive")
    stamp = (meta.get("modifiedTime") or "")[:19].replace("T", " ") or "unknown time"
    st, obj = _drive_api("POST", "%s/%s/copy?fields=id,name,size" % (drive_files_url(), q), token,
                         {"name": "%s (%s UTC)" % (name, stamp), "parents": [ledger_id]})
    if st not in (200, 201) or not obj.get("id"):
        raise GcalError("drive_http", "Could not copy %s into the History Ledger: HTTP %s" % (name, st), step="drive")
    return {"name": obj.get("name"), "drive_file_id": obj["id"], "bytes": int(meta.get("size") or 0),
            "kind": "previous version"}


EXTRA_MIME = {"restore": "text/markdown"}


def _file_sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _extra_file(kind):
    """(path, digest) for a file that goes up as itself, or (None, None) when it is missing."""
    if kind == "embed-model":
        path = _embed_model_path()
        if not os.path.isfile(path):
            return None, None
        return path, _file_sha256(path)
    if kind == "restore":
        text = restore_text().encode("utf-8")
        folder = os.path.join(_store().rivia_dir(), "backup")
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, "RESTORE.md")
        with open(path, "wb") as fh:
            fh.write(text)
        return path, hashlib.sha256(text).hexdigest()
    return None, None


def _drive_file_id(scon, name):
    return _store().get_meta(scon, "drive_file_id." + name) or None


def run_drive_backup(*, force=False, only=None, light=False):
    """Back up all of Rivia to Drive: every .db (core, emotion, body, auth, the adaptive stores in
    ~/rivia/.adaptive/state.sqlite and ~/rivia/.adaptive/mask.sqlite, and any other .db in ~/rivia, except
    the retired places, scheduler, approvals and mailbox DBs), each to its own file, plus rivia-code.tar.gz, rivia-secrets.tar.gz,
    rivia-logs.tar.gz, rivia-app.tar.gz, the embedding model and RESTORE.md, each when it changed since its
    last upload. New files go into the "Rivia (Live) [Rivia-managed]" folder, and files made before it existed
    are moved there once. Before a Drive file is updated, its
    current version is copied into the History Ledger; every .bak* copy goes there once. Nothing in Drive
    is deleted. only=("core",) limits it to those names. An existing read-only token is left in place; missing
    drive.file returns needs_relogin instead of crashing. light=True (a quick run) leaves out the big, slow-changing files (the app source, the model, RESTORE.md, images) and
    the one-time folder moves; the daily backup does those. Images (~/rivia/images/<day>/<sha256>.jpg) each go up
    once, as their own file, into "images [Rivia-managed]" inside the Live folder; never to the History Ledger, and
    never deleted in Drive."""
    out = {"ok": True, "uploaded": False, "written": False, "files": [], "ledger": [],
           "skipped": [], "skipped_invalid": 0, "not_backed_up": list(NOT_BACKED_UP)}
    try:
        try:
            tokens = load_tokens()
        except GcalError as e:
            if e.code in AUTH_FAIL_CODES:
                maybe_notify_signin_expired(e)
            raise
        scon = _state_db()
        try:
            todo = []
            for name in _top_backup_names():
                if only is not None and name not in only:
                    continue
                con = _open_part_db(name)
                if con is None:
                    continue
                try:
                    digest = _content_hash(con)
                    if force or digest != _store().get_meta(scon, "drive_hash." + name):
                        todo.append((name, _snapshot(con, name), digest))
                finally:
                    con.close()
            app_dbs, app_db_skipped = _scan_app_dbs()
            for name in app_dbs:
                if only is not None and name not in only:
                    continue
                con = None
                try:
                    con = _open_part_db(name)
                    if con is None:
                        continue
                    digest = _content_hash(con)
                    if force or digest != _store().get_meta(scon, "drive_hash." + name):
                        todo.append((name, _snapshot(con, name), digest))
                except Exception as e:  # noqa: BLE001
                    out["skipped"].append({"key": name, "error": type(e).__name__})
                    print("rivia: skipping app DB %s (%s); continuing backup." % (name, type(e).__name__),
                          file=sys.stderr)
                finally:
                    if con is not None:
                        try:
                            con.close()
                        except Exception:  # noqa: BLE001
                            pass
            for kind in ARCHIVES:
                if (only is not None and kind not in only) or (light and kind in HEAVY):
                    continue
                entries = archive_entries(kind)
                digest = _entries_hash(entries)
                if entries and (force or digest != _store().get_meta(scon, "drive_hash." + kind)):
                    todo.append((kind, _write_archive(kind, entries), digest))
            for kind in EXTRA_FILES:
                if (only is not None and kind not in only) or (light and kind in HEAVY):
                    continue
                path, digest = _extra_file(kind)
                if path and (force or digest != _store().get_meta(scon, "drive_hash." + kind)):
                    todo.append((kind, path, digest))
            all_baks, bak_skipped = _bak_items_with_counts()
            out["skipped_invalid"] = app_db_skipped + bak_skipped
            baks = [] if only is not None else [
                b for b in all_baks if not _store().get_meta(scon, "drive_bak." + b[0])]
            # Images (heavy, so never in the light backup): each one goes up once, by its key.
            images = [] if light or (only is not None and "images" not in only) else [
                i for i in image_items() if not _store().get_meta(scon, "drive_image." + i[0])]
            folders_due = only is None and not light and (_store().get_meta(scon, "drive_marked") != MANAGED_MARK
                                            or _moves_pending(scon))
            if not todo and not baks and not images and not folders_due:
                out["reason"] = out["message"] = "No changes since the last upload."
                return out
            require_scopes(SCOPE_DRIVE_FILE, tokens=tokens)
            token, _ = access_token()
            ledger_id = _ledger_folder(scon, token)
            out["ledger_folder_id"] = ledger_id
            live_id = _live_folder(scon, token)
            out["live_folder_id"] = live_id
            _store().set_meta(scon, "drive_marked", MANAGED_MARK)
            if only is None and not light:
                _move_into_live(scon, token, live_id, out)
            for name, path, digest in todo:
                is_app_db = _parse_app_db(name) is not None
                try:
                    fid = _drive_file_id(scon, name)
                    if fid:
                        kept = _ledger_copy(fid, _drive_name(name), ledger_id, token)
                        if kept:
                            out["ledger"].append(kept)
                    uploaded = upload_drive_file(path, file_id=fid, name=_drive_name(name), token=token,
                                                   parents=[live_id], mime=EXTRA_MIME.get(name))
                    if not fid:
                        _store().set_meta(scon, "drive_live_parent." + name, live_id)
                    try:
                        _store().set_meta(scon, "drive_file_id." + name, uploaded["id"])
                        _store().set_meta(scon, "drive_hash." + name, digest)
                        _store().set_meta(scon, "drive_uploaded_at", datetime.now(TZ).isoformat(timespec="seconds"))
                    except Exception as e:  # noqa: BLE001
                        print("rivia: could not record the Drive upload of %s (%s); continuing." % (name, type(e).__name__),
                              file=sys.stderr)
                    out["files"].append({"db": name, "name": uploaded.get("name") or _drive_name(name),
                                         "drive_file_id": uploaded["id"], "modifiedTime": uploaded.get("modifiedTime"),
                                         "bytes": os.path.getsize(path)})
                except Exception as e:  # noqa: BLE001
                    if not is_app_db:
                        raise
                    out["skipped"].append({"key": name, "error": type(e).__name__})
                    print("rivia: skipping app DB upload %s (%s); continuing backup." % (name, type(e).__name__),
                          file=sys.stderr)
            for key, dname, path, is_folder in baks:
                if is_folder:
                    entries = _files_under(path, os.path.basename(path) + "/")
                    folder = os.path.join(_store().rivia_dir(), "backup")
                    os.makedirs(folder, exist_ok=True)
                    path = _tar_gz(entries, os.path.join(folder, "bak-folder.tar.gz"))
                up = upload_drive_file(path, name=dname, token=token, parents=[ledger_id])
                _store().set_meta(scon, "drive_bak." + key, up["id"])
                out["ledger"].append({"name": up.get("name") or dname, "drive_file_id": up["id"],
                                      "bytes": os.path.getsize(path), "kind": ".bak copy"})
            if images:
                images_id = _images_folder(scon, token, live_id)
                out["images_folder_id"] = images_id
                out["images"] = []
                for key, dname, path in images:
                    ext = path.rsplit(".", 1)[-1].lower()
                    up = upload_drive_file(path, name=dname, token=token, parents=[images_id],
                                             mime=IMAGE_MIME.get(ext, "image/jpeg"))
                    _store().set_meta(scon, "drive_image." + key, up["id"])
                    out["images"].append({"name": up.get("name") or dname, "drive_file_id": up["id"],
                                          "bytes": os.path.getsize(path)})
        finally:
            scon.close()
        out["uploaded"] = True
        out["message"] = "Uploaded %s to Drive; %d item(s) to the History Ledger." % (
            ", ".join(f["name"] for f in out["files"]) or "nothing new", len(out["ledger"]))
        if out.get("images"):
            out["message"] += " %d new image(s)." % len(out["images"])
        return out
    except GcalError as e:
        if e.code == "needs_relogin":
            maybe_notify_missing_scopes()
        out["ok"] = False
        out["error"] = {"code": e.code, "msg": str(e), "step": e.step}
        out["status"] = clock_status()
        return out
    except Exception as e:  # noqa: BLE001
        print("rivia: Drive backup failed (%s); continuing." % type(e).__name__, file=sys.stderr)
        out["ok"] = False
        out["error"] = {"code": "internal", "msg": type(e).__name__, "step": "drive"}
        return out


def cmd_backup(argv=None):
    force = bool(argv) and "--force" in argv
    return run_drive_backup(force=force)


def cmd_events(day_arg, now=None):
    reset_clock()
    day, asked = resolve_day(day_arg, now=now)
    events = list_events(day)
    status = clock_status()
    scopes = scopes_payload()
    status.update(scopes)
    return {
        "ok": True,
        "day": day.isoformat(),
        "asked": asked,
        "events": events,
        "scopes": scopes["scopes"],
        "scopes_complete": scopes["scopes_complete"],
        "status": status,
    }


def cmd_google_login(argv):
    # Requests calendar.events.readonly + drive.file in one go (calendar is read-only since Dec 7). A leftover
    # --write flag is accepted and ignored. An existing read-only token is left alone until this login completes.
    return google_login(scope=login_scope())


def cmd_signin_check(now=None):
    """Run the Google sign-in check now (does not wait for 05:30).

    Does not mark the daily 05:30 run, so the in-server timer still
    catches up or fires at 05:30. Notification is still at most once
    per New York day.
    """
    return run_signin_check(now=now, mark_ran=False)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__ or "rivia_gcal.py google-login | events <day> | signin-check | backup")
        return 2
    cmd = argv[0]
    try:
        if cmd == "google-login":
            out = cmd_google_login(argv[1:])
        elif cmd == "events":
            if len(argv) < 2:
                raise GcalError("bad_day", "usage: rivia sched events <day>", step="input")
            out = cmd_events(argv[1])
        elif cmd == "signin-check":
            out = cmd_signin_check()
        elif cmd == "backup":
            out = cmd_backup(argv[1:])
        else:
            raise GcalError("bad_command",
                            "Unknown command: %s. Use google-login, events <day>, signin-check, or backup." % cmd,
                            step="input")
        print(json.dumps(out, indent=1))
        return 0 if out.get("ok") else 1
    except GcalError as e:
        print(json.dumps(fail_payload(e), indent=1))
        return 1
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"ok": False,
                          "error": {"code": "internal", "msg": repr(e), "step": "calendar"},
                          "status": clock_status()}, indent=1))
        return 1


if __name__ == "__main__":
    sys.exit(main())
