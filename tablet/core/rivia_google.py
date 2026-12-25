# rivia_google.py: Google sign-in credentials and tokens, shared by core and the calendar/Drive
# code. Core uses it for the app's Google sign-in (POST /phone/v1/login); rivia_gcal.py uses it for Calendar reads and
# Drive backups. Plain urllib, no Google library. Never print or log token values.
#
# Client id/secret come from the environment (rivia.sh loads ~/.rivia/.env). The refresh token
# is saved to ~/.rivia/google_token.json, mode 600.
from __future__ import annotations

import base64
import contextlib
import contextvars
import fcntl
import hashlib
import http.client
import json
import os
import posixpath
import re
import secrets
import socket
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo

TZ = ZoneInfo("America/New_York")

SCOPE_READ = "https://www.googleapis.com/auth/calendar.events.readonly"
SCOPE_DRIVE_FILE = "https://www.googleapis.com/auth/drive.file"
# What the saved sign-in must have: calendar READ and Drive file backup. Dec 7 (piece 3e, D4): Rivia never writes the
# calendar, so calendar.app.created is no longer asked for or required. (SCOPES_WRITE is kept as an alias for
# REQUIRED_SCOPES so existing callers and tests stay unchanged.)
REQUIRED_SCOPES = (SCOPE_READ, SCOPE_DRIVE_FILE)
SCOPES_WRITE = REQUIRED_SCOPES
SCOPE_ALL = " ".join(REQUIRED_SCOPES)
# Standard OpenID Connect identity scopes returned by Google during phone sign-in (needed for id_token/email).
OIDC_SCOPES = frozenset({
    "openid",
    "email",
    "profile",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/userinfo.profile",
})
# Changing labels in his Gmail (T295). Google has no smaller permission for it: this one would also cover sending, so
# _check_gmail_change below lets exactly one kind of request through.
SCOPE_GMAIL_CHANGE = "https://www.googleapis.com/auth/gmail.modify"
# Permissions only a routine needs: Google is asked for them once Jordan has switched one of its routines on, not before.
ROUTINE_SCOPES = {SCOPE_GMAIL_CHANGE: ("blocked_mail", "tech_news")}
# Legacy scope still requested by the current Android APK (GoogleRiviaAuthHelper.kt) until the next app build
# drops it; expected on phone sign-in, never added to allowed_scopes() or connector manifests.
LEGACY_PHONE_SCOPES = frozenset({"https://www.googleapis.com/auth/calendar.app.created"})
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
HTTP_TIMEOUT = 10
CONNECTOR_API_PREFIX = "https://www.googleapis.com/"
CONNECTOR_CONNECT_TIMEOUT = 5
CONNECTOR_FIRST_TRY_S = 2.5   # a good connection stands in 0.1 s; about 1 in 100 hangs and is tried again after this
CONNECTOR_READ_TIMEOUT = 15
CONNECTOR_TOTAL_BUDGET_S = 20.0
CONNECTOR_HTTP_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE"})
CLOCK_GAP_S = 120
TOKEN_SKEW_S = 60

FIX_LOGIN = "Google sign-in expired or was revoked. Run: rivia sched google-login"
FIX_RELOGIN = (
    "Google sign-in is missing the Drive backup scope. "
    "Run: rivia sched google-login"
)


# What may appear in a reply, a log or a notice (T171 round 2, h): Google scope URLs and the known short names, and
# short plain labels. Anything else is left out, never echoed.
SCOPE_RE = re.compile(r"^(?:https://www\.googleapis\.com/auth/[A-Za-z0-9._-]{1,100}|openid|email|profile)$")
LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,39}$")
NAME_RE = re.compile(r"^[a-z0-9_]{2,24}$")
ERROR_CODE_RE = re.compile(r"^[a-z_]{1,40}\Z")


# Google refusing this client or this grant: the saved token can't be used (like invalid_grant).
CLIENT_REFUSED = frozenset({"invalid_client", "unauthorized_client"})


def clean_scopes(scopes):
    """The scope strings that match SCOPE_RE, in order, without repeats."""
    out = []
    for x in scopes or ():
        if isinstance(x, str) and SCOPE_RE.match(x) and x not in out:
            out.append(x)
    return out


def safe_error_code(value, default="error"):
    """Provider error text is reduced to its error code (letters and underscores) or `default`."""
    return value if isinstance(value, str) and ERROR_CODE_RE.match(value) else default


class GcalError(Exception):
    def __init__(self, code, msg, step="calendar", **extra):
        super().__init__(msg)
        self.code = code
        self.step = step
        self.extra = extra


def auth_url():
    return os.environ.get("RIVIA_GOOGLE_AUTH_URL", AUTH_URL)


def token_url():
    return os.environ.get("RIVIA_GOOGLE_TOKEN_URL", TOKEN_URL)


def dot_dir():
    override = os.environ.get("RIVIA_DOTDIR")
    if override:
        return override
    return os.path.expanduser("~/.rivia")


def token_path():
    override = os.environ.get("RIVIA_GOOGLE_TOKEN_PATH")
    if override:
        return override
    return os.path.join(dot_dir(), "google_token.json")


def _parse_env_file(path, out):
    try:
        with open(path) as f:
            lines = f.readlines()
    except OSError:
        return
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        k, v = k.strip(), v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
            v = v[1:-1]
        if k.startswith("RIVIA_GOOGLE_") and k not in out:
            out[k] = v


def load_google_env():
    """Fill RIVIA_GOOGLE_* from ~/.rivia/.env or ~/rivia/.env if they are not already set."""
    if os.environ.get("RIVIA_GOOGLE_CLIENT_ID") and os.environ.get("RIVIA_GOOGLE_CLIENT_SECRET") \
            and os.environ.get("RIVIA_GOOGLE_WEB_CLIENT_ID") and os.environ.get("RIVIA_GOOGLE_WEB_CLIENT_SECRET"):
        return
    found = {}
    _parse_env_file(os.path.join(dot_dir(), ".env"), found)
    _parse_env_file(os.path.expanduser(os.path.join(os.environ.get("RIVIA_DIR", "~/rivia"), ".env")), found)
    for k, v in found.items():
        os.environ.setdefault(k, v)


def client_creds():
    load_google_env()
    cid = (os.environ.get("RIVIA_GOOGLE_CLIENT_ID") or "").strip()
    sec = (os.environ.get("RIVIA_GOOGLE_CLIENT_SECRET") or "").strip()
    if not cid or not sec:
        raise GcalError(
            "not_configured",
            "Missing RIVIA_GOOGLE_CLIENT_ID or RIVIA_GOOGLE_CLIENT_SECRET. "
            "Quen puts them in ~/.rivia/.env (never paste them in chat).",
            step="input",
        )
    return cid, sec


def pkce():
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


# Last observed clock gap (Google Date header minus local now), seconds, or None.
_clock_gap_s = None


def reset_clock():
    global _clock_gap_s
    _clock_gap_s = None


def note_clock(date_header):
    """Compare Google's Date header with the local clock. A gap over 2 minutes is reported in status."""
    global _clock_gap_s
    if not date_header:
        return
    try:
        google_t = datetime.strptime(date_header.strip(), "%a, %d %b %Y %H:%M:%S GMT")
        # HTTP dates are GMT
        from datetime import timezone
        google_s = google_t.replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return
    _clock_gap_s = google_s - time.time()


def clock_status():
    gap = _clock_gap_s
    if gap is None:
        return {"clock_gap_s": None, "clock_ok": True}
    return {"clock_gap_s": int(round(gap)), "clock_ok": abs(gap) <= CLOCK_GAP_S}


def web_client_creds():
    """(client_id, client_secret, client_tag) for the app's Google sign-in (POST /phone/v1/login).
    The Android app's serverClientId must be a Web application client. google-login uses a
    random 127.0.0.1 port, which only a Desktop client allows, so a separate Web client can be
    set as RIVIA_GOOGLE_WEB_CLIENT_ID / _SECRET; tokens it issues are saved with client "web" so
    refresh uses the same client. Unset: the usual RIVIA_GOOGLE_CLIENT_ID / _SECRET (tag None)."""
    load_google_env()
    cid = (os.environ.get("RIVIA_GOOGLE_WEB_CLIENT_ID") or "").strip()
    sec = (os.environ.get("RIVIA_GOOGLE_WEB_CLIENT_SECRET") or "").strip()
    if cid and sec:
        return cid, sec, "web"
    cid, sec = client_creds()
    return cid, sec, None


def creds_for(tokens):
    """The client that issued a saved token: the Web client for a "web" token, else the usual one."""
    if (tokens or {}).get("client") == "web":
        cid, sec, tag = web_client_creds()
        if tag == "web":
            return cid, sec
        raise GcalError("calendar_login_expired",
                        "This Google token came from the app sign-in, but RIVIA_GOOGLE_WEB_CLIENT_ID / "
                        "_SECRET are not set. Sign in again in the app, or run: rivia sched google-login")
    return client_creds()


def scope_set(scope):
    if not scope:
        return set()
    return set(str(scope).replace(",", " ").split())


def granted_scopes(tokens=None):
    if tokens is None:
        try:
            tokens = load_tokens()
        except GcalError:
            return set()
    return scope_set(tokens.get("scope") or "")


def has_scopes(*needed, tokens=None):
    have = granted_scopes(tokens)
    return set(needed) <= have


def missing_scopes(*needed, tokens=None):
    have = granted_scopes(tokens)
    return [s for s in needed if s not in have]


def scopes_payload(tokens=None):
    """Granted OAuth scopes on the saved token. Safe if no token is present.
    scopes_complete is True only when the token has REQUIRED_SCOPES, every permission a switched-on connector needs,
    and the connector list could be read (T171: a sign-in that quietly lost Gmail or calendar-change permission used
    to read as complete). It also carries missing_permissions (by connector, full scope strings), missing_scopes,
    needed_scopes, connectors_checked and needs_relogin (something is really missing, as opposed to unknown)."""
    if tokens is None:
        try:
            tokens = load_tokens()
        except GcalError:
            tokens = {}
    out = {"scopes": clean_scopes(sorted(granted_scopes(tokens)))}
    out.update(permissions_payload(tokens=tokens))
    base = has_scopes(*REQUIRED_SCOPES, tokens=tokens)
    out["scopes_complete"] = bool(base and not out["missing_scopes"] and out["connectors_checked"])
    out["needs_relogin"] = bool(not base or out["missing_scopes"])
    return out


# ---------- What a sign-in must grant (T171) ----------

BASE_GROUP = "rivia"
BASE_LABEL = "Calendar and backup"


def _connector_scope_ok(scope):
    """The scopes a connector may ask for: the server's own rule (never Drive) plus the strict pattern."""
    return isinstance(scope, str) and bool(SCOPE_RE.match(scope)) and "/auth/drive" not in scope.lower()


def _connector_manifests():
    """[(name, label, [scopes])] for every connector the server would load. The loaded list when the server has
    loaded connectors; otherwise the manifests on disk (so `rivia sched ...` in its own process sees them too). A
    manifest the server would reject (bad name, a Drive or odd scope) is skipped, as the server skips it. A manifest
    that can't be read raises when its switch is on, so the caller says it couldn't check."""
    import rivia_connectors as connectors
    if connectors._CONNECTORS:
        for rec in connectors._CONNECTORS:
            if not rec.get("ok") and NAME_RE.match(str(rec.get("name"))) and _connector_switched_on(rec["name"]):
                raise RuntimeError("a switched-on connector failed to load")
        return [(rec["name"], rec.get("label") or rec["name"], list(rec.get("google_scopes") or ()))
                for rec in connectors._CONNECTORS if rec.get("ok")]
    if not connectors.connectors_enabled():
        return []
    root = connectors.connectors_dir()
    if not os.path.isdir(root):
        return []
    out = []
    for entry in sorted(os.listdir(root)):
        mpath = os.path.join(root, entry, "manifest.json")
        if entry.startswith(".") or not os.path.isfile(mpath):
            continue
        try:
            with open(mpath) as f:
                m = json.load(f)
            if not isinstance(m, dict):
                raise ValueError("shape")
        except (OSError, ValueError):
            if NAME_RE.match(entry) and _connector_switched_on(entry):
                raise RuntimeError("manifest unreadable")
            continue
        name, raw = m.get("name"), m.get("google_scopes")
        scopes = [x.strip() for x in raw] if isinstance(raw, list) and all(isinstance(x, str) and x.strip() for x in raw) else None
        if not isinstance(name, str) or not NAME_RE.match(name) or name != entry or scopes is None \
                or not all(_connector_scope_ok(x) for x in scopes):
            if NAME_RE.match(entry) and _connector_switched_on(entry):   # the server won't load it: can't say what it needs
                raise RuntimeError("a switched-on connector's manifest is not valid")
            continue
        label = m.get("label")
        out.append((name, label if isinstance(label, str) and LABEL_RE.match(label) else name, scopes))
    return out


def _connector_switched_on(name):
    """True when Jordan's switch connector.<name> is on. Works in the server (registered switches) and in a separate
    process (the saved choice in the switches file). Raises when the switches file can't be read."""
    import rivia_toggles as toggles
    pid = "connector.%s" % name
    if pid in toggles.BY_ID:
        return bool(toggles.runs(pid))
    known, unknown, _problem, broken = toggles._read_file_parts()
    if broken:
        raise RuntimeError("switches unreadable")
    choice = known.get(pid, unknown.get(pid, False))
    return choice is True and toggles.env_allows("RIVIA_CONNECTORS")


def scope_wanted(scope):
    """False for a permission only a routine needs (ROUTINE_SCOPES) while none of those routines is switched on, or
    when the switches can't be read. True for every other scope. Never raises."""
    names = ROUTINE_SCOPES.get(scope)
    if names is None:
        return True
    try:
        import rivia_toggles as toggles
        known, unknown, _problem, broken = ({}, {}, None, False)
        if any("routine.%s" % n not in toggles.BY_ID for n in names):   # a separate process: his saved choice
            known, unknown, _problem, broken = toggles._read_file_parts()
        for n in names:
            pid = "routine.%s" % n
            if (toggles.runs(pid) if pid in toggles.BY_ID else not broken and known.get(pid, unknown.get(pid)) is True):
                return True
    except Exception:  # noqa: BLE001
        pass
    return False


def needed_permissions():
    """What the saved Google token must grant: REQUIRED_SCOPES plus the scopes of every connector switched on
    (without those only a routine needs, while its routines are off).
    Returns {"groups": [{"connector", "label", "scopes"}], "needed": [scope, ...], "checked": bool}. The first group
    is always the base set. A scope two connectors share is listed under both. If the connector list, a switched-on
    connector's manifest or the switches can't be read, only the base set is returned and checked is False.
    Never raises."""
    groups = [{"connector": BASE_GROUP, "label": BASE_LABEL, "scopes": list(REQUIRED_SCOPES)}]
    checked = True
    try:
        for name, label, scopes in _connector_manifests():
            extra = [x for x in scopes if x not in REQUIRED_SCOPES and scope_wanted(x)]
            if not extra or not all(_connector_scope_ok(x) for x in extra):
                continue
            if _connector_switched_on(name):
                groups.append({"connector": name, "label": label if LABEL_RE.match(str(label)) else name,
                               "scopes": extra})
    except Exception:  # noqa: BLE001
        groups = groups[:1]
        checked = False
    needed = []
    for g in groups:
        for x in g["scopes"]:
            if x not in needed:
                needed.append(x)
    return {"groups": groups, "needed": needed, "checked": checked}


def missing_permissions_for(granted, need=None):
    """The groups of `need` (default needed_permissions()) with the scopes `granted` (a set) lacks:
    [{"connector", "label", "scopes"}]. Empty when nothing is missing."""
    need = need or needed_permissions()
    out = []
    for g in need["groups"]:
        lacking = [x for x in g["scopes"] if x not in granted]
        if lacking:
            out.append({"connector": g["connector"], "label": g["label"], "scopes": lacking})
    return out


def permissions_payload(tokens=None, *, granted=None, need=None):
    """{"missing_permissions": [by connector], "missing_scopes": [flat full strings], "needed_scopes": [...],
    "connectors_checked": bool}. Scope names only, never token values. Never raises."""
    if granted is None:
        granted = granted_scopes(tokens)
    need = need or needed_permissions()
    missing = missing_permissions_for(set(granted), need)
    flat = []
    for g in missing:
        flat.extend(x for x in g["scopes"] if x not in flat)
    out = {"missing_permissions": missing, "missing_scopes": flat, "needed_scopes": list(need["needed"]),
           "connectors_checked": bool(need["checked"])}
    if not need["checked"]:
        out["note"] = "couldn't check connectors"
    return out


def allowed_scopes() -> set[str]:
    """REQUIRED_SCOPES union every loaded connector's manifest google_scopes."""
    out = set(REQUIRED_SCOPES)
    try:
        import rivia_connectors as connectors
        for s in connectors.declared_google_scopes():
            if isinstance(s, str) and s.strip():
                out.add(s.strip())
    except Exception:  # noqa: BLE001
        pass
    out.update(needed_permissions()["needed"])  # a separate process (rivia sched google-login) has no loaded list
    return out


def unexpected_scopes(tokens=None) -> list[str]:
    """Sorted granted scope names outside allowed_scopes() | OIDC_SCOPES | LEGACY_PHONE_SCOPES.
    Scope names only, never token values."""
    have = granted_scopes(tokens)
    expected = allowed_scopes() | OIDC_SCOPES | LEGACY_PHONE_SCOPES
    return sorted(have - expected)


def login_scope():
    """Scopes requested by rivia sched google-login: calendar read and Drive file backup, plus those of every
    connector that is switched on (the same set the app is told to ask for). With no connector on, SCOPE_ALL."""
    return " ".join(needed_permissions()["needed"])


def require_scopes(*needed, tokens=None):
    if missing_scopes(*needed, tokens=tokens):
        raise GcalError("needs_relogin", FIX_RELOGIN, step="auth")


def fail_payload(err: GcalError):
    out = {"ok": False, "error": {"code": err.code, "msg": str(err), "step": err.step},
           "status": clock_status()}
    if err.extra:
        out["error"].update(err.extra)
    return out


def _http(method, url, headers=None, data=None, timeout=HTTP_TIMEOUT):
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read()
            note_clock(r.headers.get("Date"))
            return r.status, dict(r.headers), body
    except urllib.error.HTTPError as e:
        body = e.read() if e.fp else b""
        note_clock(e.headers.get("Date") if e.headers else None)
        return e.code, dict(e.headers or {}), body


def _is_timeout(exc):
    if isinstance(exc, TimeoutError):
        return True
    if isinstance(exc, socket.timeout):
        return True
    if isinstance(exc, urllib.error.URLError):
        reason = exc.reason
        if isinstance(reason, (TimeoutError, socket.timeout)):
            return True
        if "timed out" in str(reason).lower():
            return True
    return False


def http_request(method, url, headers=None, data=None, timeout=HTTP_TIMEOUT, *, retries=1):
    """One request, with optional retry on timeout or 5xx (default 1 retry)."""
    last = None
    attempts = (1, 2) if retries else (1,)
    for attempt in attempts:
        try:
            status, hdrs, body = _http(method, url, headers=headers, data=data, timeout=timeout)
        except Exception as e:  # noqa: BLE001
            last = e
            if attempt == 1 and retries and _is_timeout(e):
                continue
            raise GcalError("calendar_http", "Google request failed: %s" % e)
        if status >= 500 and attempt == 1 and retries:
            last = status
            continue
        return status, hdrs, body
    if isinstance(last, int):
        raise GcalError("calendar_http", "Google returned HTTP %s after a retry." % last)
    raise GcalError("calendar_http", "Google request timed out after a retry.")


def _token_error(body):
    try:
        data = json.loads(body.decode() if isinstance(body, (bytes, bytearray)) else body)
    except ValueError:
        data = {}
    err = data.get("error")
    if err == "invalid_grant":
        raise GcalError("calendar_login_expired", FIX_LOGIN)
    code = safe_error_code(err)
    raise GcalError("calendar_token", "Google token request failed: %s" % code, provider=code)


def exchange_code(code, verifier, redirect_uri):
    cid, sec = client_creds()
    payload = urllib.parse.urlencode({
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri,
        "client_id": cid,
        "client_secret": sec,
        "code_verifier": verifier,
    }).encode()
    status, _, body = http_request("POST", token_url(),
                                   headers={"Content-Type": "application/x-www-form-urlencoded"},
                                   data=payload)
    if status != 200:
        _token_error(body)
    data = json.loads(body.decode())
    if not data.get("refresh_token"):
        raise GcalError(
            "no_refresh_token",
            "Google did not return a refresh token. Revoke Rivia in Google Account "
            "permissions and run: rivia sched google-login",
        )
    return data


def _refresh_tokens(tokens, *, timeout=HTTP_TIMEOUT, retries=1):
    """Ask Google for a new access token; returns the updated token dict without saving it. Google's id_token, if it
    sends one, is kept under "_id_token" (never saved)."""
    cid, sec = creds_for(tokens)
    refresh = tokens.get("refresh_token")
    if not refresh:
        raise GcalError("calendar_login_expired", FIX_LOGIN)
    payload = urllib.parse.urlencode({
        "grant_type": "refresh_token",
        "refresh_token": refresh,
        "client_id": cid,
        "client_secret": sec,
    }).encode()
    status, _, body = http_request("POST", token_url(),
                                   headers={"Content-Type": "application/x-www-form-urlencoded"},
                                   data=payload, timeout=timeout, retries=retries)
    if status != 200:
        _token_error(body)
    data = json.loads(body.decode())
    tokens = dict(tokens)
    tokens["access_token"] = data["access_token"]
    expires_in = int(data.get("expires_in") or 3600)
    tokens["expiry"] = int(time.time()) + expires_in
    if data.get("refresh_token"):
        tokens["refresh_token"] = data["refresh_token"]
    if data.get("scope"):
        tokens["scope"] = data["scope"]
    if data.get("id_token"):
        tokens["_id_token"] = data["id_token"]
    return tokens


RECORD_KEYS = ("refresh_token", "access_token", "expiry", "scope", "token_type", "account", "client")


def _record(t):
    return tuple((t or {}).get(k) or None for k in RECORD_KEYS)


def refresh_access(tokens, *, timeout=HTTP_TIMEOUT, retries=1):
    """Refresh and save, but only if the whole record on disk is still the one this started from, and never when the
    file is missing or can't be read. If something else saved first (a sign-in, another refresh), use its token, and
    try once more from it if it has expired. Returns the tokens to use."""
    started = tokens
    new = tokens
    for attempt in (1, 2):
        new = _refresh_tokens(started, timeout=timeout, retries=retries)
        if save_locked(new, expect=started):
            return new
        try:
            started = load_tokens()
        except GcalError:
            return new
        if int(started.get("expiry") or 0) > time.time() + TOKEN_SKEW_S and started.get("access_token"):
            return started
    return started


def claims_sub(id_token):
    """Google's opaque account id (`sub`) from an id_token that came straight from Google's token endpoint; None if
    there is none. Not signature-checked, for the same reason as in rivia_applogin."""
    if not id_token or not isinstance(id_token, str):
        return None
    try:
        import jwt
        sub = jwt.decode(id_token, options={"verify_signature": False}).get("sub")
    except Exception:  # noqa: BLE001
        return None
    return sub if isinstance(sub, str) and 0 < len(sub) <= 255 else None


def same_account(saved, new_sub, probed_sub=None):
    """Is the saved token the same Google account as a new sign-in whose `sub` is new_sub? True: proven (the stored
    account id, the id_token a test refresh returned, or the saved token came from the phone path, which checks the
    account). False: it is a different account. None: no proof. Never the address."""
    if not new_sub:
        return None
    known = (saved or {}).get("account") or probed_sub
    if known:
        return known == new_sub
    if (saved or {}).get("client") == "web":
        return True
    return None


def refresh_probe(tokens, *, total=5.0):
    """Does this saved token still refresh? Nothing is saved. Returns {"state", "tokens", "sub"}: state "alive" (tokens
    is Google's updated copy: new scopes, maybe a new refresh token) or "dead" (Google refused it, or its client setup
    is missing or wrong: it can't be used) or "unknown" (network, timeout, a server error). `total` seconds by the
    clock, not per socket call."""
    if not (tokens or {}).get("refresh_token"):
        return {"state": "dead", "tokens": None, "sub": None}
    box = {}

    def run():
        try:
            creds_for(tokens)
        except GcalError:
            box["state"] = "dead"
            return
        try:
            box["tokens"] = _refresh_tokens(tokens, timeout=min(total, HTTP_TIMEOUT), retries=0)
            box["state"] = "alive"
        except GcalError as e:
            refused = e.code == "calendar_login_expired" or e.extra.get("provider") in CLIENT_REFUSED
            box["state"] = "dead" if refused else "unknown"
        except Exception:  # noqa: BLE001
            box["state"] = "unknown"

    th = threading.Thread(target=run, daemon=True)
    th.start()
    th.join(total)
    state = box.get("state", "unknown")
    new = box.get("tokens") if state == "alive" else None
    sub = claims_sub((new or {}).get("_id_token"))
    return {"state": state, "tokens": new, "sub": sub}


@contextlib.contextmanager
def token_lock(name=""):
    """One lock across processes, a lock file next to the token. Hold it for read, decide and save; never across a
    network call."""
    path = token_path() + (".%s.lock" % name if name else ".lock")
    os.makedirs(os.path.dirname(os.path.abspath(path)), mode=0o700, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def read_disk_tokens():
    """The token file as it is now (a dict) or None if there is none or it can't be read."""
    try:
        with open(token_path()) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def save_locked(tokens, *, expect=None):
    """Save under the lock. expect: the whole record the new tokens were made from; if the file is missing, can't be
    read, or now holds something else, nothing is written (returns False)."""
    with token_lock():
        if expect is not None:
            cur = read_disk_tokens()
            if not cur or _record(cur) != _record(expect):
                return False
        save_tokens(tokens)
        return True


def load_tokens():
    path = token_path()
    try:
        with open(path) as f:
            data = json.load(f)
    except FileNotFoundError:
        raise GcalError("calendar_login_expired",
                        "No Google token yet. Run: rivia sched google-login")
    except (OSError, ValueError) as e:
        raise GcalError("calendar_token", "Could not read %s: %s" % (path, e))
    if not isinstance(data, dict) or not data.get("refresh_token"):
        raise GcalError("calendar_login_expired", FIX_LOGIN)
    return data


def save_tokens(tokens):
    path = token_path()
    os.makedirs(os.path.dirname(path) or ".", mode=0o700, exist_ok=True)
    os.chmod(os.path.dirname(os.path.abspath(path)), 0o700)
    tmp = "%s.tmp-%d-%s" % (path, os.getpid(), secrets.token_hex(4))
    payload = {
        "refresh_token": tokens["refresh_token"],
        "access_token": tokens.get("access_token") or "",
        "expiry": int(tokens.get("expiry") or 0),
        "scope": tokens.get("scope") or SCOPE_READ,
        "token_type": tokens.get("token_type") or "Bearer",
    }
    if tokens.get("client") == "web":  # issued to the Web client by the app's sign-in
        payload["client"] = "web"
    if isinstance(tokens.get("account"), str) and tokens["account"]:  # Google's opaque id (sub), never the address
        payload["account"] = tokens["account"]
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(payload, f, indent=1)
            f.write("\n")
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    os.replace(tmp, path)
    os.chmod(path, 0o600)
    return path


def access_token(*, timeout=HTTP_TIMEOUT, retries=1):
    tokens = load_tokens()
    expiry = int(tokens.get("expiry") or 0)
    if tokens.get("access_token") and expiry > time.time() + TOKEN_SKEW_S:
        return tokens["access_token"], tokens
    tokens = refresh_access(tokens, timeout=timeout, retries=retries)
    return tokens["access_token"], tokens


# ---------- Per-connector Google API requests (connectors never see a token) ----------

FILES_DRIVE_FIELDS = "id,name,mimeType,trashed,modifiedTime,webViewLink"
_FILES_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,128}\Z")
_FORBIDDEN_ENCODED_PATH_RE = re.compile(r"%(?:2[ef]|5c|0[0ad])", re.IGNORECASE)
_FORBIDDEN_SHEETS_ENCODED_RE = re.compile(r"%(?:2[ef]|5c|0[0ad]|3f|23)", re.IGNORECASE)
_SHEETS_A1_RANGE_RE = re.compile(
    r"^(?:"
    r"(?:'[^'/\\?#\x00-\x1f]{1,100}'!|[A-Za-z0-9_ -]{1,100}!)"
    r"(?:[A-Za-z]{1,3}\d{0,7}(?::[A-Za-z]{1,3}\d{0,7})?|\d{1,7}:\d{1,7})"
    r"|"
    r"[A-Za-z]{1,3}\d{0,7}(?::[A-Za-z]{1,3}\d{0,7})?"
    r"|"
    r"\d{1,7}:\d{1,7}"
    r"|"
    r"[A-Za-z0-9_ -]{1,100}"
    r")\Z"
)

# Per-connector Google API policy in core (never in connector manifests).
# Only the installed "files" connector may use drive.file, and only on the exact Docs/Sheets/Slides/Drive-metadata
# endpoints below; every {id} must match _FILES_ID_RE and already exist in files.db (created by this connector).
CONNECTOR_API_RULES = {
    "files": {
        "allowed_scopes": frozenset({SCOPE_DRIVE_FILE}),
        "hosts": frozenset({
            "docs.googleapis.com",
            "sheets.googleapis.com",
            "slides.googleapis.com",
            "www.googleapis.com",
        }),
        "endpoints": (
            ("docs.googleapis.com", "POST", "docs_create"),
            ("docs.googleapis.com", "GET", "docs_get"),
            ("docs.googleapis.com", "POST", "docs_batch"),
            ("sheets.googleapis.com", "POST", "sheets_create"),
            ("sheets.googleapis.com", "GET", "sheets_get"),
            ("sheets.googleapis.com", "POST", "sheets_batch"),
            ("sheets.googleapis.com", "GET", "sheets_values_get"),
            ("sheets.googleapis.com", "PUT", "sheets_values_put"),
            ("sheets.googleapis.com", "POST", "sheets_values_append"),
            ("slides.googleapis.com", "POST", "slides_create"),
            ("slides.googleapis.com", "GET", "slides_get"),
            ("slides.googleapis.com", "POST", "slides_batch"),
            ("www.googleapis.com", "GET", "drive_meta"),
        ),
    },
    "gmail": {
        "allowed_scopes": None,  # manifest scopes (never /auth/drive)
        "hosts": frozenset({"www.googleapis.com"}),
        "methods": frozenset({"GET"}),
        "path_prefixes": ("/gmail/v1/users/me/",),
    },
    "calendar": {
        "allowed_scopes": None,  # manifest scopes (never /auth/drive)
        "hosts": frozenset({"www.googleapis.com"}),
        "methods": CONNECTOR_HTTP_METHODS,
        "path_prefixes": ("/calendar/v3/calendars/",),
    },
}

_SHEETS_GET_PARAMS = frozenset({"includeGridData", "ranges"})
_SHEETS_VALUES_GET_PARAMS = {
    "valueRenderOption": frozenset({"FORMATTED_VALUE", "UNFORMATTED_VALUE", "FORMULA"}),
    "majorDimension": frozenset({"ROWS", "COLUMNS"}),
}
_SHEETS_VALUES_PUT_PARAMS = {
    "valueInputOption": frozenset({"RAW", "USER_ENTERED"}),
    "includeValuesInResponse": frozenset({"true", "false"}),
    # T253 note1: the formula view of what was written, in the write's own answer.
    "responseValueRenderOption": frozenset({"FORMULA"}),
}
_SHEETS_VALUES_APPEND_PARAMS = {
    "valueInputOption": frozenset({"RAW", "USER_ENTERED"}),
    "insertDataOption": frozenset({"OVERWRITE", "INSERT_ROWS"}),
    "includeValuesInResponse": frozenset({"true", "false"}),
    "responseValueRenderOption": frozenset({"FORMULA"}),
}

# T253 note1: the one Drive list the files connector may ask for (current names and trash of her own files).
FILES_DRIVE_LIST_Q = ("mimeType = 'application/vnd.google-apps.document' or "
                     "mimeType = 'application/vnd.google-apps.spreadsheet' or "
                     "mimeType = 'application/vnd.google-apps.presentation'")
FILES_DRIVE_LIST_FIELDS = "nextPageToken,files(id,name,trashed,modifiedTime,webViewLink)"
FILES_DRIVE_LIST_PAGE_SIZE = "200"


def _is_drive_path(path: str) -> bool:
    """True when URL path targets Google Drive (/drive/ or /upload/drive/, including decoded/normalized)."""
    raw = (path or "").lower()
    dec = urllib.parse.unquote(path or "").lower()
    for p in (raw, dec, posixpath.normpath(raw or "/"), posixpath.normpath(dec or "/")):
        if p == "/drive" or p.startswith("/drive/") or p == "/upload/drive" or p.startswith("/upload/drive/"):
            return True
    return False


def _is_gmail_path(path: str) -> bool:
    """True when a URL path targets Gmail, however it is written."""
    raw = (path or "").lower()
    dec = urllib.parse.unquote(path or "").lower()
    return any("/gmail/" in p + "/" for p in (raw, dec, posixpath.normpath(raw or "/"), posixpath.normpath(dec or "/")))


def _parse_connector_url(url):
    """Parse and syntax-check a connector HTTPS URL. Returns SplitResult or None."""
    if not isinstance(url, str) or not url:
        return None
    if any(ch.isspace() or ord(ch) < 32 for ch in url):
        return None
    if "\\" in url or "#" in url:
        return None
    try:
        u = urllib.parse.urlsplit(url)
    except ValueError:
        return None
    if (
        u.scheme != "https"
        or not u.hostname
        or u.netloc != u.hostname
        or u.port is not None
        or "@" in u.netloc
        or u.fragment
        or not u.path.startswith("/")
        or "//" in u.path
    ):
        return None
    if _FORBIDDEN_ENCODED_PATH_RE.search(u.path):
        return None
    parts = u.path.split("/")[1:]
    if any(seg in ("", ".", "..") for seg in parts):
        return None
    return u


def _is_allowed_google_api_url(url) -> bool:
    u = _parse_connector_url(url)
    return u is not None and u.hostname == "www.googleapis.com"


def _collect_query_items(raw_query: str, params):
    """Combine URL query string and params dict into [(k, v), ...] or return (None, err_code, err_msg)."""
    items = []
    if raw_query:
        try:
            items.extend(urllib.parse.parse_qsl(raw_query, keep_blank_values=True, strict_parsing=True))
        except ValueError:
            return None, "bad_url", "malformed query string"
    if params is not None:
        if not isinstance(params, dict):
            return None, "bad_params", "params must be a dict"
        for k, v in params.items():
            if not isinstance(k, str) or not k:
                return None, "bad_params", "param keys must be non-empty strings"
            if isinstance(v, (list, tuple)):
                for sub in v:
                    items.append((k, str(sub)))
            else:
                items.append((k, str(v)))
    return items, None, None


def _files_db_path():
    """Path to the files connector's files.db if it exists as a plain file inside its own folder, else None."""
    try:
        import rivia_connector_compat as compat
        root = os.path.expanduser(os.environ.get("RIVIA_DIR", "~/rivia"))
        folder = compat.existing_data_dir(root, "files")
        if not folder:
            return None
        path = os.path.join(folder, "files.db")
        if os.path.islink(path) or not os.path.isfile(path):
            return None
        if os.path.dirname(os.path.realpath(path)) != os.path.realpath(folder):
            return None
        return path
    except Exception:  # noqa: BLE001
        return None


def _files_connector_owns_id(file_id: str, expected_kinds: tuple[str, ...]) -> bool:
    """True only when file_id exists in files.db with one of expected_kinds. Fail-closed."""
    if not isinstance(file_id, str) or not _FILES_ID_RE.match(file_id):
        return False
    db_path = _files_db_path()
    if not db_path:
        return False
    con = None
    try:
        uri = "file:%s?mode=ro" % urllib.parse.quote(db_path, safe="/:")
        con = sqlite3.connect(uri, uri=True, timeout=5)
        row = con.execute("select kind from files where id = ?", (file_id,)).fetchone()
        return bool(row and row[0] in expected_kinds)
    except Exception:  # noqa: BLE001
        return False
    finally:
        if con is not None:
            try:
                con.close()
            except Exception:  # noqa: BLE001
                pass


def _valid_sheets_range(raw_segment: str) -> bool:
    """Validate one URL path segment holding a Sheets A1 range (may be percent-encoded)."""
    if not raw_segment or len(raw_segment) > 300:
        return False
    if _FORBIDDEN_SHEETS_ENCODED_RE.search(raw_segment):
        return False
    decoded = urllib.parse.unquote(raw_segment)
    if not decoded or len(decoded) > 200:
        return False
    if any(ord(ch) < 32 for ch in decoded) or "/" in decoded or "\\" in decoded or ".." in decoded:
        return False
    return bool(_SHEETS_A1_RANGE_RE.match(decoded))


def _check_enum_params(qitems, allowed_map) -> bool:
    seen = set()
    for k, v in qitems:
        if k not in allowed_map or k in seen:
            return False
        if v not in allowed_map[k]:
            return False
        seen.add(k)
    return True


def _valid_drive_list_params(qitems) -> bool:
    """Exactly q, fields and pageSize with the fixed values, and optionally one pageToken."""
    want = {"q": FILES_DRIVE_LIST_Q, "fields": FILES_DRIVE_LIST_FIELDS, "pageSize": FILES_DRIVE_LIST_PAGE_SIZE}
    seen = set()
    for k, v in qitems:
        if k in seen:
            return False
        seen.add(k)
        if k == "pageToken":
            if not v:
                return False
            continue
        if k not in want or v != want[k]:
            return False
    return all(k in seen for k in want)


def _files_db_ids() -> set:
    """Every id in the files connector's files.db. Empty (fail-closed) when it can't be read."""
    db_path = _files_db_path()
    if not db_path:
        return set()
    con = None
    try:
        uri = "file:%s?mode=ro" % urllib.parse.quote(db_path, safe="/:")
        con = sqlite3.connect(uri, uri=True, timeout=5)
        return {row[0] for row in con.execute("select id from files").fetchall() if isinstance(row[0], str)}
    except Exception:  # noqa: BLE001
        return set()
    finally:
        if con is not None:
            try:
                con.close()
            except Exception:  # noqa: BLE001
                pass


def _filter_drive_list(parsed):
    """Drop every file from a Drive list answer whose id isn't in files.db (backups, older documents)."""
    if not isinstance(parsed, dict) or not isinstance(parsed.get("files"), list):
        return parsed
    owned = _files_db_ids()
    out = dict(parsed)
    out["files"] = [f for f in parsed["files"] if isinstance(f, dict) and isinstance(f.get("id"), str) and f["id"] in owned]
    return out


def _check_files_request(verb: str, u, qitems):
    """Strict host, method, path, query and ID-ownership guard for the installed 'files' connector.
    Returns (None, None) when allowed, else (err_code, err_msg)."""
    host = u.hostname
    path = u.path
    parts = path.split("/")[1:]

    if host == "docs.googleapis.com":
        if "%" in path:
            return "bad_url", "percent-encoding is not allowed in Docs paths"
        if path == "/v1/documents":
            if verb != "POST":
                return "bad_method", "only POST is allowed on /v1/documents"
            if qitems:
                return "bad_url", "query parameters are not allowed on /v1/documents"
            return None, None
        if len(parts) == 3 and parts[0] == "v1" and parts[1] == "documents":
            tail = parts[2]
            if tail.endswith(":batchUpdate"):
                if verb != "POST":
                    return "bad_method", "only POST is allowed on documents:batchUpdate"
                fid = tail[:-len(":batchUpdate")]
                if not _FILES_ID_RE.match(fid):
                    return "bad_url", "invalid document id"
                if qitems:
                    return "bad_url", "query parameters are not allowed on documents:batchUpdate"
                if not _files_connector_owns_id(fid, ("doc",)):
                    return "unknown_file_id", "file id was not created by the files connector"
                return None, None
            if ":" not in tail and _FILES_ID_RE.match(tail):
                if verb != "GET":
                    return "bad_method", "only GET is allowed on /v1/documents/{id}"
                if qitems:
                    return "bad_url", "query parameters are not allowed on /v1/documents/{id}"
                if not _files_connector_owns_id(tail, ("doc",)):
                    return "unknown_file_id", "file id was not created by the files connector"
                return None, None
        return "bad_url", "disallowed Docs API path"

    if host == "sheets.googleapis.com":
        if path == "/v4/spreadsheets":
            if "%" in path:
                return "bad_url", "percent-encoding is not allowed in Sheets create path"
            if verb != "POST":
                return "bad_method", "only POST is allowed on /v4/spreadsheets"
            if qitems:
                return "bad_url", "query parameters are not allowed on /v4/spreadsheets"
            return None, None
        if len(parts) == 3 and parts[0] == "v4" and parts[1] == "spreadsheets":
            if "%" in path:
                return "bad_url", "percent-encoding is not allowed in Sheets id path"
            tail = parts[2]
            if tail.endswith(":batchUpdate"):
                if verb != "POST":
                    return "bad_method", "only POST is allowed on spreadsheets:batchUpdate"
                fid = tail[:-len(":batchUpdate")]
                if not _FILES_ID_RE.match(fid):
                    return "bad_url", "invalid spreadsheet id"
                if qitems:
                    return "bad_url", "query parameters are not allowed on spreadsheets:batchUpdate"
                if not _files_connector_owns_id(fid, ("sheet",)):
                    return "unknown_file_id", "file id was not created by the files connector"
                return None, None
            if ":" not in tail and _FILES_ID_RE.match(tail):
                if verb != "GET":
                    return "bad_method", "only GET is allowed on /v4/spreadsheets/{id}"
                seen_inc = False
                for k, v in qitems:
                    if k not in _SHEETS_GET_PARAMS:
                        return "bad_url", "disallowed query parameter on spreadsheets GET"
                    if k == "includeGridData":
                        if seen_inc or v not in ("true", "false"):
                            return "bad_url", "invalid includeGridData parameter"
                        seen_inc = True
                if not _files_connector_owns_id(tail, ("sheet",)):
                    return "unknown_file_id", "file id was not created by the files connector"
                return None, None
        if len(parts) == 5 and parts[0] == "v4" and parts[1] == "spreadsheets" and parts[3] == "values":
            fid = parts[2]
            raw_range = parts[4]
            if "%" in fid or not _FILES_ID_RE.match(fid):
                return "bad_url", "invalid spreadsheet id"
            if verb == "GET":
                if not _valid_sheets_range(raw_range):
                    return "bad_url", "invalid Sheets values range"
                if not _check_enum_params(qitems, _SHEETS_VALUES_GET_PARAMS):
                    return "bad_url", "disallowed query parameter on Sheets values GET"
            elif verb == "PUT":
                if not _valid_sheets_range(raw_range):
                    return "bad_url", "invalid Sheets values range"
                if not _check_enum_params(qitems, _SHEETS_VALUES_PUT_PARAMS):
                    return "bad_url", "disallowed query parameter on Sheets values PUT"
            elif verb == "POST":
                if not raw_range.endswith(":append"):
                    return "bad_url", "only :append is allowed for POST on Sheets values"
                if not _valid_sheets_range(raw_range[:-len(":append")]):
                    return "bad_url", "invalid Sheets values range"
                if not _check_enum_params(qitems, _SHEETS_VALUES_APPEND_PARAMS):
                    return "bad_url", "disallowed query parameter on Sheets values POST"
            else:
                return "bad_method", "method %s is not allowed on Sheets values" % verb
            if not _files_connector_owns_id(fid, ("sheet",)):
                return "unknown_file_id", "file id was not created by the files connector"
            return None, None
        return "bad_url", "disallowed Sheets API path"

    if host == "slides.googleapis.com":
        if "%" in path:
            return "bad_url", "percent-encoding is not allowed in Slides paths"
        if path == "/v1/presentations":
            if verb != "POST":
                return "bad_method", "only POST is allowed on /v1/presentations"
            if qitems:
                return "bad_url", "query parameters are not allowed on /v1/presentations"
            return None, None
        if len(parts) == 3 and parts[0] == "v1" and parts[1] == "presentations":
            tail = parts[2]
            if tail.endswith(":batchUpdate"):
                if verb != "POST":
                    return "bad_method", "only POST is allowed on presentations:batchUpdate"
                fid = tail[:-len(":batchUpdate")]
                if not _FILES_ID_RE.match(fid):
                    return "bad_url", "invalid presentation id"
                if qitems:
                    return "bad_url", "query parameters are not allowed on presentations:batchUpdate"
                if not _files_connector_owns_id(fid, ("slides",)):
                    return "unknown_file_id", "file id was not created by the files connector"
                return None, None
            if ":" not in tail and _FILES_ID_RE.match(tail):
                if verb != "GET":
                    return "bad_method", "only GET is allowed on /v1/presentations/{id}"
                if qitems:
                    return "bad_url", "query parameters are not allowed on /v1/presentations/{id}"
                if not _files_connector_owns_id(tail, ("slides",)):
                    return "unknown_file_id", "file id was not created by the files connector"
                return None, None
        return "bad_url", "disallowed Slides API path"

    if host == "www.googleapis.com":
        if "%" in path:
            return "bad_url", "percent-encoding is not allowed in Drive metadata path"
        if parts == ["drive", "v3", "files"]:
            if verb != "GET":
                return "bad_method", "only GET is allowed on the Drive file list"
            if not _valid_drive_list_params(qitems):
                return "bad_url", "Drive list GET requires the exact files list query"
            return None, None
        if len(parts) == 4 and parts[0] == "drive" and parts[1] == "v3" and parts[2] == "files":
            fid = parts[3]
            if verb != "GET":
                return "bad_method", "only GET is allowed on Drive file metadata"
            if ":" in fid or not _FILES_ID_RE.match(fid):
                return "bad_url", "invalid Drive file id"
            if qitems != [("fields", FILES_DRIVE_FIELDS)]:
                return "bad_url", "Drive metadata GET requires exact fields=%s and no other params" % FILES_DRIVE_FIELDS
            if not _files_connector_owns_id(fid, ("doc", "sheet", "slides")):
                return "unknown_file_id", "file id was not created by the files connector"
            return None, None
        return "bad_url", "Google Drive URLs are reserved for the backup"

    return "bad_url", "disallowed Google API host for files connector"


def _check_connector_url_policy(connector_name: str, verb: str, url, params, is_installed_files: bool):
    """Validate URL, HTTP method, query params, and per-connector policy before any token or network call.
    Returns (None, None) on success, else (err_code, err_msg)."""
    u = _parse_connector_url(url)
    if u is None:
        return "bad_url", "disallowed Google API URL"
    qitems, qerr, qmsg = _collect_query_items(u.query, params)
    if qerr is not None:
        return qerr, qmsg

    if connector_name == "files":
        if not is_installed_files:
            return "bad_connector", "files connector policy applies only to the installed files connector"
        return _check_files_request(verb, u, qitems)

    if u.hostname != "www.googleapis.com":
        return "bad_url", "URL must start with https://www.googleapis.com/"
    if _is_drive_path(u.path):
        return "bad_url", "Google Drive URLs are reserved for the backup"
    if connector_name != "gmail" and _is_gmail_path(u.path):   # the sign-in is shared, his mail isn't (T295)
        return "bad_url", "only the Gmail connector may reach Gmail"

    rule = CONNECTOR_API_RULES.get(connector_name)
    if rule is not None:
        if verb not in rule["methods"]:
            return "bad_method", "method %s is not allowed for connector %s" % (verb, connector_name)
        prefixes = rule.get("path_prefixes") or ()
        if prefixes and not any(u.path.startswith(p) for p in prefixes):
            return "bad_url", "disallowed Google API path for connector %s" % connector_name
    return None, None


# ---------- The one change in his Gmail (T295) ----------

GMAIL_CHANGE_URL = "https://www.googleapis.com/gmail/v1/users/me/messages/batchModify"
GMAIL_CHANGE_MAX = 100
_GMAIL_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,64}\Z")
_OWN_LABEL_RE = re.compile(r"^Label_[A-Za-z0-9_-]{1,64}\Z")   # labels he made; Gmail's own (TRASH, SPAM, INBOX...) never look like this
_GMAIL_CHANGE: contextvars.ContextVar[bool] = contextvars.ContextVar("rivia_gmail_change", default=False)


@contextlib.contextmanager
def gmail_change_open():
    """The door to that change. Only core/rivia_mail_sort.py opens it, around its one label call. No tool and no
    connector can: a connector may import nothing but the kit. tests/test_mail_limits.py looks for anyone else."""
    mark = _GMAIL_CHANGE.set(True)
    try:
        yield
    finally:
        _GMAIL_CHANGE.reset(mark)


def _check_gmail_change(verb, url, params, body):
    """What may ever be changed in Jordan's Gmail: put ONE of his own labels on up to 100 emails and, if asked, take
    them out of the inbox. Everything else that isn't a GET (trash, delete, spam, send, drafts, filters, new labels,
    read marks) is refused here, before any token or network. Returns (None, None) or (code, message)."""
    if not _GMAIL_CHANGE.get():
        return "bad_method", "method %s is not allowed for connector gmail" % verb
    if verb != "POST" or url != GMAIL_CHANGE_URL or params:
        return "bad_url", "in Gmail only the label call is allowed"
    if not isinstance(body, dict) or set(body) != {"ids", "addLabelIds", "removeLabelIds"}:
        return "bad_body", "the label call takes ids, addLabelIds and removeLabelIds"
    ids, add, remove = body["ids"], body["addLabelIds"], body["removeLabelIds"]
    if not isinstance(ids, list) or not 1 <= len(ids) <= GMAIL_CHANGE_MAX \
            or not all(isinstance(x, str) and _GMAIL_ID_RE.match(x) for x in ids) or len(set(ids)) != len(ids):
        return "bad_body", "1 to %d different email ids" % GMAIL_CHANGE_MAX
    if not isinstance(add, list) or len(add) != 1 or not isinstance(add[0], str) or not _OWN_LABEL_RE.match(add[0]):
        return "bad_body", "exactly one of his own labels"
    if remove not in ([], ["INBOX"]):
        return "bad_body", "nothing but the inbox mark may be taken off"
    return None, None


def _scrub_secrets(obj, secret_values):
    """Remove any token value from a response object or error message before returning to a connector."""
    secrets_list = [s for s in secret_values if isinstance(s, str) and len(s) >= 4]
    if not secrets_list:
        return obj
    if isinstance(obj, str):
        out = obj
        for s in secrets_list:
            if s in out:
                out = out.replace(s, "[redacted]")
        return out
    if isinstance(obj, list):
        return [_scrub_secrets(x, secrets_list) for x in obj]
    if isinstance(obj, dict):
        return {_scrub_secrets(k, secrets_list) if isinstance(k, str) else k: _scrub_secrets(v, secrets_list)
                for k, v in obj.items()}
    return obj


def _connector_http(method, url, headers, data, connect_timeout=CONNECTOR_CONNECT_TIMEOUT, read_timeout=CONNECTOR_READ_TIMEOUT):
    """Plain HTTPS request with separate connect (5 s) and read (15 s) timeouts. A connection that hangs is given up after
    2.5 s and opened once more: nothing was sent by then, so that is safe for every method."""
    u = urllib.parse.urlsplit(url)
    target = u.path or "/"
    if u.query:
        target = "%s?%s" % (target, u.query)
    conn = http.client.HTTPSConnection(u.hostname, 443, timeout=min(CONNECTOR_FIRST_TRY_S, connect_timeout))
    try:
        try:
            conn.connect()
        except (TimeoutError, ConnectionError):
            conn.close()
            conn = http.client.HTTPSConnection(u.hostname, 443, timeout=connect_timeout)
            conn.connect()
        if conn.sock is not None:
            conn.sock.settimeout(read_timeout)
        conn.request(method, target, body=data, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        resp_headers = dict(resp.getheaders())
        note_clock(resp.getheader("Date"))
        return resp.status, resp_headers, raw
    finally:
        conn.close()


# Test hooks: tests replace CONNECTOR_HTTP or CONNECTOR_MONO to fake Google API responses and clocks.
CONNECTOR_HTTP = _connector_http
CONNECTOR_MONO = time.monotonic


def _connector_err(code, msg):
    return 0, {"ok": False, "code": code, "error": {"code": code, "msg": msg}}


CONNECTOR_MIN_TIMEOUT_S = 1.0


def clamp_connector_timeout(timeout_s=None):
    """Overall deadline in seconds for one connector request: default and max CONNECTOR_TOTAL_BUDGET_S, min CONNECTOR_MIN_TIMEOUT_S."""
    cap = float(CONNECTOR_TOTAL_BUDGET_S)
    if timeout_s is None or isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)):
        return cap
    if timeout_s != timeout_s:  # NaN
        return cap
    return max(min(CONNECTOR_MIN_TIMEOUT_S, cap), min(float(timeout_s), cap))


def connector_api_request(connector_name, method, url, *, params=None, body=None, scopes, timeout_s=None):
    """Make an authenticated Google API call on behalf of the currently executing loaded connector.

    - must be called inside a loaded connector tool call (or confirmed run) matching connector_name
    - url must start with https://www.googleapis.com/ and never target /drive/ or /upload/drive/
    - scopes must be a subset of that connector's manifest google_scopes (never /auth/drive)
    - enforces an overall deadline across refresh and 401 retry: 20 s by default, or timeout_s (clamped to 1..20 s)
    - fetches/refreshes tokens internally (one refresh on 401), never returns or logs a token
    - never raises; returns (status, json_or_None)
    """
    secret_vals = []
    try:
        if not isinstance(connector_name, str) or not connector_name.strip():
            return _connector_err("bad_connector", "invalid connector name")

        import rivia_connectors as connectors
        active_connector = connectors.current_connector()
        if active_connector is None or active_connector != connector_name:
            return _connector_err("wrong_connector", "google_request must be called from inside the matching connector tool")

        if not isinstance(method, str) or method.strip().upper() not in CONNECTOR_HTTP_METHODS:
            return _connector_err("bad_method", "unsupported HTTP method")
        verb = method.strip().upper()

        manifest_scopes = connectors.connector_google_scopes(connector_name)
        if manifest_scopes is None:
            return _connector_err("bad_connector", "connector is not loaded")

        is_installed_files = connector_name == "files" and connectors.is_installed_connector("files")
        u_req = _parse_connector_url(url) if is_installed_files else None
        if connector_name == "scripts":
            import rivia_google_scripts as scripts_guard   # its own address and its own rules, the content included
            pol_err, pol_msg = scripts_guard.check_call(verb, url, params, body,
                                                        installed=connectors.is_installed_connector("scripts"))
        elif connector_name == "gmail" and verb != "GET":
            pol_err, pol_msg = _check_gmail_change(verb, url, params, body)
        else:
            pol_err, pol_msg = _check_connector_url_policy(connector_name, verb, url, params, is_installed_files)
        if pol_err is not None:
            return _connector_err(pol_err, pol_msg)

        if not isinstance(scopes, (list, tuple, set, frozenset)) or not scopes:
            return _connector_err("bad_scope", "scopes must be a non-empty list of strings")
        req_scopes = []
        for s in scopes:
            if not isinstance(s, str) or not s.strip():
                return _connector_err("bad_scope", "every scope must be a non-empty string")
            cs = s.strip()
            if "/auth/drive" in cs.lower() and not (is_installed_files and cs == SCOPE_DRIVE_FILE):
                return _connector_err("undeclared_scope", "Google Drive scopes are not available to connectors")
            if cs not in req_scopes:
                req_scopes.append(cs)

        if is_installed_files:
            connector_allowed = set(CONNECTOR_API_RULES["files"]["allowed_scopes"])
        else:
            connector_allowed = {s for s in manifest_scopes if "/auth/drive" not in s.lower()}
        if any(s not in connector_allowed for s in req_scopes):
            return _connector_err("undeclared_scope", "scope is not declared in this connector's manifest")

        full_url = url
        if params is not None:
            if not isinstance(params, dict):
                return _connector_err("bad_params", "params must be a dict")
            if params:
                qs = urllib.parse.urlencode(params, doseq=True)
                full_url = "%s%s%s" % (url, "&" if "?" in url else "?", qs)

        data = None
        if body is not None:
            try:
                data = json.dumps(body).encode("utf-8")
            except (TypeError, ValueError):
                return _connector_err("bad_body", "body must be JSON-serializable")

        deadline = CONNECTOR_MONO() + clamp_connector_timeout(timeout_s)

        def _remaining():
            return deadline - CONNECTOR_MONO()

        try:
            tokens = load_tokens()
        except GcalError as e:
            return _connector_err(e.code, str(e))
        if tokens.get("refresh_token"):
            secret_vals.append(tokens["refresh_token"])
        if tokens.get("access_token"):
            secret_vals.append(tokens["access_token"])

        miss = missing_scopes(*req_scopes, tokens=tokens)
        if miss:
            return 0, {"ok": False, "code": "needs_google_permission", "scopes": miss}

        rem = _remaining()
        if rem <= 0:
            return _connector_err("timeout", "Google request exceeded overall time budget")

        try:
            tok, tokens = access_token(timeout=min(HTTP_TIMEOUT, rem), retries=0)
        except GcalError as e:
            if _remaining() <= 0 or "timed out" in str(e).lower():
                return _connector_err("timeout", "Google request exceeded overall time budget")
            return _connector_err(e.code, _scrub_secrets(str(e), secret_vals))
        secret_vals.append(tok)
        if tokens.get("refresh_token"):
            secret_vals.append(tokens["refresh_token"])

        miss = missing_scopes(*req_scopes, tokens=tokens)
        if miss:
            return 0, {"ok": False, "code": "needs_google_permission", "scopes": miss}

        def _do_req(bearer):
            rem_now = _remaining()
            if rem_now <= 0:
                return None, None, None
            ct = min(CONNECTOR_CONNECT_TIMEOUT, rem_now)
            rt = min(CONNECTOR_READ_TIMEOUT, rem_now)
            hdrs = {"Authorization": "Bearer " + bearer, "Accept": "application/json"}
            if data is not None:
                hdrs["Content-Type"] = "application/json"
            return CONNECTOR_HTTP(verb, full_url, hdrs, data, ct, rt)

        try:
            status, _rh, raw = _do_req(tok)
        except Exception as e:  # noqa: BLE001
            if _is_timeout(e) or _remaining() <= 0:
                return _connector_err("timeout", "Google request exceeded overall time budget")
            return _connector_err("calendar_http", "Google request failed (%s)" % type(e).__name__)
        if status is None:
            return _connector_err("timeout", "Google request exceeded overall time budget")

        if status == 401:
            rem = _remaining()
            if rem <= 0:
                return _connector_err("timeout", "Google request exceeded overall time budget")
            try:
                tokens = refresh_access(tokens, timeout=min(HTTP_TIMEOUT, rem), retries=0)
            except GcalError as e:
                if _remaining() <= 0 or "timed out" in str(e).lower():
                    return _connector_err("timeout", "Google request exceeded overall time budget")
                return _connector_err(e.code, _scrub_secrets(str(e), secret_vals))
            tok = tokens.get("access_token") or ""
            secret_vals.append(tok)
            if tokens.get("refresh_token"):
                secret_vals.append(tokens["refresh_token"])
            miss = missing_scopes(*req_scopes, tokens=tokens)
            if miss:
                return 0, {"ok": False, "code": "needs_google_permission", "scopes": miss}
            if _remaining() <= 0:
                return _connector_err("timeout", "Google request exceeded overall time budget")
            try:
                status, _rh, raw = _do_req(tok)
            except Exception as e:  # noqa: BLE001
                if _is_timeout(e) or _remaining() <= 0:
                    return _connector_err("timeout", "Google request exceeded overall time budget")
                return _connector_err("calendar_http", "Google request failed (%s)" % type(e).__name__)
            if status is None:
                return _connector_err("timeout", "Google request exceeded overall time budget")
            if status == 401:
                return 401, {"ok": False, "code": "calendar_login_expired",
                             "error": {"code": "calendar_login_expired", "msg": FIX_LOGIN}}

        parsed = None
        if raw and raw.strip():
            try:
                parsed = json.loads(raw.decode("utf-8", errors="replace"))
            except ValueError:
                parsed = None
        parsed = _scrub_secrets(parsed, secret_vals)
        if is_installed_files and u_req is not None and u_req.hostname == "www.googleapis.com" \
                and u_req.path == "/drive/v3/files":
            parsed = _filter_drive_list(parsed)
        return int(status), parsed
    except Exception as e:  # noqa: BLE001
        return _connector_err("calendar_http", "Google request failed (%s)" % type(e).__name__)
