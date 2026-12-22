# rivia_appkit.py (core): the ONLY Rivia module a connector under tablet/connectors/ may import.
#
# Connectors are plug-and-play tool folders. The kit gives each connector a narrow, safe door to:
#   - its own private data folder under ~/rivia/connectors/<name>/ (mode 700, created on first use)
#   - its own sqlite databases inside that folder (file mode 600)
#   - read-only check of its own switch ("connector.<name>")
#   - New York time helpers (rivia_time)
#   - standard ok/fail tool reply builders
#   - authenticated Google API calls for declared scopes (connectors never see a token)
#   - key-authenticated Google Maps Platform calls with daily caps (connectors never see the key)
#
# Safety boundary: this module binds only the specific functions it uses (never whole Rivia
# modules) and exposes no state writes outside ~/rivia/connectors/<name>/, no switch writes, no
# skill changes, no access to tokens or ~/.rivia (except the Maps key, read only inside maps_request
# and sent only to Google), and nothing that touches her mood.
from datetime import datetime
from http.client import HTTPSConnection as _HTTPSConnection
from json import dumps as _json_dumps, load as _json_load, loads as _json_loads
from os import (
    O_CREAT as _O_CREAT,
    O_RDWR as _O_RDWR,
    chmod as _chmod,
    close as _os_close,
    environ as _environ,
    open as _os_open,
)
from os.path import (
    abspath as _abspath,
    dirname as _dirname,
    expanduser as _expanduser,
    isfile as _isfile,
    join as _join,
)
from re import IGNORECASE as _IGNORECASE, compile as _re_compile
from sqlite3 import Connection as _Connection, connect as _sqlite_connect
from urllib.parse import parse_qsl as _parse_qsl, urlencode as _urlencode, urlsplit as _urlsplit

from rivia_connector_compat import (
    resolve_data_dir as _resolve_data_dir,
    resolve_data_file as _resolve_data_file,
)
from rivia_connector_settings import CONNECTOR_NAME_RE
from rivia_connectors import current_connector as _current_connector, current_tool_kind as _current_tool_kind
from rivia_google import (
    CONNECTOR_CONNECT_TIMEOUT as _CONNECTOR_CONNECT_TIMEOUT,
    CONNECTOR_READ_TIMEOUT as _CONNECTOR_READ_TIMEOUT,
    _is_timeout as _is_timeout,
    _scrub_secrets as _scrub_secrets,
    clamp_connector_timeout as _clamp_connector_timeout,
    connector_api_request as _google_api_request,
    dot_dir as _dot_dir,
    note_clock as _note_clock,
)
from rivia_time import day_key as _day_key, dt as _dt, now_s as _now_s
from rivia_toggles import runs as _runs

_DB_NAME_RE = _re_compile(r"^[a-z0-9_]{1,40}\.db$")
_SECRET_WORD_RE = _re_compile(r"(token|secret|credential)", _IGNORECASE)


def _check_connector_name(name: str) -> str:
    if not isinstance(name, str) or not CONNECTOR_NAME_RE.match(name):
        raise ValueError("invalid connector name %r (must be 2-24 lowercase letters, digits or underscores)" % (name,))
    return name


def _rivia_root() -> str:
    return _expanduser(_environ.get("RIVIA_DIR", "~/rivia"))


def connector_dir(name: str) -> str:
    """Return this connector's data folder (~/rivia/connectors/<name>/), creating it with mode 700 on first use."""
    clean = _check_connector_name(name)
    folder = _resolve_data_dir(_rivia_root(), clean, create=True)
    _chmod(folder, 0o700)
    return folder


def open_db(name: str, filename: str | None = None) -> _Connection:
    """Open a sqlite database inside ~/rivia/connectors/<name>/ (file mode 600, default '<name>.db')."""
    clean = _check_connector_name(name)
    fname = ("%s.db" % clean) if filename is None else filename
    if (
        not isinstance(fname, str)
        or not _DB_NAME_RE.match(fname)
        or ".." in fname
        or "/" in fname
        or "\\" in fname
        or _SECRET_WORD_RE.search(fname)
    ):
        raise ValueError("invalid connector database filename %r" % (fname,))
    folder = connector_dir(clean)
    db_path = _join(folder, fname)
    if _dirname(_abspath(db_path)) != _abspath(folder):
        raise ValueError("database path escapes connector data folder: %r" % (fname,))
    fd = _os_open(db_path, _O_CREAT | _O_RDWR, 0o600)
    _os_close(fd)
    _chmod(db_path, 0o600)
    con = _sqlite_connect(db_path, timeout=10, isolation_level=None)
    _chmod(db_path, 0o600)
    return con


def switch_on(name: str) -> bool:
    """Read-only check: True when this connector's switch ('connector.<name>') is currently running."""
    clean = _check_connector_name(name)
    return bool(_runs("connector.%s" % clean))


def now() -> datetime:
    """Current time in New York (America/New_York), via rivia_time."""
    return _dt(_now_s())


def today() -> str:
    """Today's date in New York (YYYY-MM-DD), via rivia_time."""
    return _day_key(_now_s())


def google_next_page(params: dict, response) -> dict | None:
    """Paging for a Google list call: params for the next page of response, or None when there is none. Connectors
    use this so they never handle Google's page-token field themselves (connector code may not contain that word)."""
    if params is not None and not isinstance(params, dict):
        return None
    nxt = response.get("nextPageToken") if isinstance(response, dict) else None
    if not isinstance(nxt, str) or not nxt or len(nxt) > 4096:
        return None
    return {**(params or {}), "pageToken": nxt}


def quiet_hours_end() -> str:
    """Read-only: when Jordan's quiet hours end ("HH:MM", New York time), from his speaking-up settings; "09:00" when
    they can't be read. Never raises. (Reminders without a time go off at this time, Dec 18.)"""
    try:
        import rivia_speak as _speak
        end = _speak.get_settings().get("quiet_end")
        if isinstance(end, str) and _re_compile(r"([01]\d|2[0-3]):[0-5]\d").fullmatch(end):
            return end
    except Exception:  # noqa: BLE001
        pass
    return "09:00"


def ok(**data) -> dict:
    """Build a success tool reply dict ({'ok': True, ...})."""
    out = {"ok": True}
    out.update(data)
    out["ok"] = True
    return out


def fail(code: str, msg: str) -> dict:
    """Build a failure tool reply dict ({'ok': False, 'code': ..., 'error': {'code': ..., 'msg': ...}})."""
    c = str(code or "tool_error")
    m = str(msg or "")
    return {"ok": False, "code": c, "error": {"code": c, "msg": m}}


# T155 round 2: a reading tool can't change anything. While a `reads` tool (or any summary_fn) runs, every kit request is
# GET-only, plus this exact list of read-only Maps POSTs (they ask a question; they change nothing). Refused before the
# network. Enforced here because the kit is the only door a connector has to the network.
_READ_ONLY_POSTS = frozenset({
    "https://routes.googleapis.com/directions/v2:computeRoutes",
    "https://routes.googleapis.com/distanceMatrix/v2:computeRouteMatrix",
    "https://places.googleapis.com/v1/places:searchText",
})


def _read_only_now() -> bool:
    return _current_tool_kind() == "reads"


def _read_only_refusal(method, url) -> str | None:
    """Why a request must not be sent right now, or None. Only reads tools are restricted."""
    if not _read_only_now():
        return None
    verb = method.strip().upper() if isinstance(method, str) else ""
    if verb == "GET":
        return None
    base = url.split("?", 1)[0] if isinstance(url, str) else ""
    if verb == "POST" and base in _READ_ONLY_POSTS:
        return None
    return "a reading tool can only GET (or ask one of the read-only Maps questions); it cannot %s" % (verb or "send")


def google_request(
    connector: str,
    method: str,
    url: str,
    *,
    params: dict | None = None,
    body: dict | list | None = None,
    scopes: list[str] | tuple[str, ...],
    timeout_s: float | None = None,
) -> tuple[int, dict | list | None]:
    """Authenticated Google API request for a connector's declared scopes (never returns or logs a token).

    URL must start with https://www.googleapis.com/ (never /drive/ or /upload/drive/).
    Scopes must be declared in this connector's manifest google_scopes, and connector must match the
    currently running connector tool. Never raises; returns (status, json_or_None).
    timeout_s is the overall deadline for this one request (default and max 20 s, min 1 s; clamped).
    """
    try:
        clean = _check_connector_name(connector)
    except ValueError:
        return 0, fail("bad_connector", "invalid connector name")
    why = _read_only_refusal(method, url)
    if why is not None:
        return 0, fail("read_only", why)
    return _google_api_request(clean, method, url, params=params, body=body, scopes=scopes, timeout_s=timeout_s)


# ---------- Google Maps Platform API-key helper (connectors never see the key) ----------

_MAPS_DEFAULT_CAPS = {
    "routes": 290,
    "route_matrix": 290,
    "places_search": 145,
    "places_details": 145,
    "geocode": 290,
}
_MAPS_API_HOSTS = {
    "routes": "routes.googleapis.com",
    "route_matrix": "routes.googleapis.com",
    "places_search": "places.googleapis.com",
    "places_details": "places.googleapis.com",
    "geocode": "geocode.googleapis.com",
}
_MAPS_MASK_REQUIRED_APIS = frozenset({"routes", "route_matrix", "places_search", "places_details"})
_MAPS_HTTP_METHODS = frozenset({"GET", "POST"})
_MAPS_GEOCODE_PATH = "/v4beta/geocode/address"
_MAPS_CALLS_SCHEMA = (
    "create table if not exists calls("
    "day text not null, "
    "api text not null, "
    "n integer not null default 0, "
    "primary key (day, api)"
    ")"
)


def _validate_maps_url(api: str, url: str) -> str:
    if not isinstance(url, str) or not url:
        raise ValueError("maps URL must be a non-empty string")
    if any(ch.isspace() or ord(ch) < 32 for ch in url):
        raise ValueError("maps URL contains whitespace or control characters")
    try:
        u = _urlsplit(url)
    except ValueError as e:
        raise ValueError("invalid maps URL") from e
    if u.scheme != "https" or u.port is not None or "@" in u.netloc or u.fragment:
        raise ValueError("disallowed maps URL")
    expected_host = _MAPS_API_HOSTS[api]
    if u.netloc != expected_host or u.hostname != expected_host:
        raise ValueError("disallowed maps host for api %r" % (api,))
    if ".." in u.path:
        raise ValueError("disallowed path in maps URL")
    if expected_host == "geocode.googleapis.com":
        if u.path != _MAPS_GEOCODE_PATH:
            raise ValueError("disallowed geocode.googleapis.com path (only /v4beta/geocode/address is allowed)")
    else:
        if not u.path.startswith("/") or len(u.path) <= 1:
            raise ValueError("maps URL must include a path")
    if u.query:
        for qk, _qv in _parse_qsl(u.query, keep_blank_values=True):
            if qk.strip().lower() == "key":
                raise ValueError("API key must never be sent in a URL")
    return url


def _validate_maps_field_mask(api: str, field_mask: str | None) -> str | None:
    required = api in _MAPS_MASK_REQUIRED_APIS
    if field_mask is None:
        if required:
            raise ValueError("field_mask is required for %r" % (api,))
        return None
    if not isinstance(field_mask, str):
        raise ValueError("field_mask must be a string")
    clean = field_mask.strip()
    if not clean:
        if required:
            raise ValueError("field_mask is required for %r" % (api,))
        return None
    if any(ord(ch) < 32 for ch in clean):
        raise ValueError("field_mask contains control characters")
    if "*" in clean:
        raise ValueError("wildcard field_mask is not allowed")
    parts = [p.strip() for p in clean.split(",")]
    if any(not p for p in parts):
        raise ValueError("field_mask contains an empty field")
    return ",".join(parts)


def _read_maps_key() -> str | None:
    key_path = _join(_dot_dir(), "maps.key")
    try:
        with open(key_path, encoding="utf-8") as fh:
            raw = fh.read().strip()
    except OSError:
        return None
    if not raw or any(ch.isspace() or ord(ch) < 32 for ch in raw):
        return None
    return raw


def _maps_daily_cap(connector: str, api: str) -> int:
    default_cap = _MAPS_DEFAULT_CAPS[api]
    cfg_path = _resolve_data_file(_rivia_root(), connector, "maps.json")
    if not _isfile(cfg_path):
        return default_cap
    try:
        with open(cfg_path, encoding="utf-8") as fh:
            raw = _json_load(fh)
    except (OSError, ValueError, TypeError):
        return default_cap
    if not isinstance(raw, dict):
        return default_cap
    caps = raw.get("daily_caps")
    if not isinstance(caps, dict):
        return default_cap
    val = caps.get(api)
    if isinstance(val, int) and not isinstance(val, bool):
        return max(0, min(val, default_cap))
    return default_cap


def _maps_call_cost(api: str, body: dict | list | None) -> int:
    if api == "route_matrix" and isinstance(body, dict):
        origins = body.get("origins")
        dests = body.get("destinations")
        if isinstance(origins, list) and isinstance(dests, list) and origins and dests:
            return len(origins) * len(dests)
    return 1


def _maps_http(method: str, url: str, headers: dict, data: bytes | None, connect_timeout: float, read_timeout: float):
    u = _urlsplit(url)
    target = u.path or "/"
    if u.query:
        target = "%s?%s" % (target, u.query)
    conn = _HTTPSConnection(u.hostname, 443, timeout=connect_timeout)
    try:
        conn.connect()
        if conn.sock is not None:
            conn.sock.settimeout(read_timeout)
        conn.request(method, target, body=data, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        resp_headers = dict(resp.getheaders())
        _note_clock(resp.getheader("Date"))
        return resp.status, resp_headers, raw
    finally:
        conn.close()


# Test hooks: tests may replace _MAPS_HTTP or _MAPS_NOW without touching Google or real clocks.
_MAPS_HTTP = _maps_http
_MAPS_NOW = _now_s


def _maps_today() -> str:
    if _MAPS_NOW is not _now_s:
        return _day_key(_MAPS_NOW())
    return today()


def _maps_reserve_quota(connector: str, api: str, day: str, cost: int, cap: int) -> bool:
    con = open_db(connector, "maps.db")
    try:
        con.execute(_MAPS_CALLS_SCHEMA)
        con.execute("begin immediate")
        try:
            row = con.execute("select n from calls where day = ? and api = ?", (day, api)).fetchone()
            current = int(row[0]) if row else 0
            if current + cost > cap:
                con.execute("rollback")
                return False
            con.execute(
                "insert into calls(day, api, n) values (?, ?, ?) "
                "on conflict(day, api) do update set n = n + excluded.n",
                (day, api, cost),
            )
            con.execute("commit")
            return True
        except Exception:
            con.execute("rollback")
            raise
    finally:
        con.close()


def maps_request(
    connector: str,
    api: str,
    method: str,
    url: str,
    *,
    body: dict | list | None = None,
    params: dict | None = None,
    field_mask: str | None = None,
    timeout_s: float | None = None,
) -> tuple[int, dict | list | None]:
    """Key-authenticated Google Maps Platform request with per-API daily caps (connectors never see the key).

    Reads the API key from ~/.rivia/maps.key on each call and sends it ONLY as the X-Goog-Api-Key
    header (never in a URL, log, exception message, or return value). Enforces exact host allowlist,
    required non-wildcard X-Goog-FieldMask for Routes and Places, and daily per-API caps in
    ~/rivia/connectors/<connector>/maps.db. Raises ValueError on disallowed host, API, method, or field_mask.
    """
    clean_connector = _check_connector_name(connector)
    if clean_connector != "maps":
        raise ValueError("maps_request is reserved for the 'maps' connector")
    active = _current_connector()
    if active is not None and active != clean_connector:
        raise ValueError("maps_request must be called from inside the matching connector tool")

    if not isinstance(api, str) or api not in _MAPS_DEFAULT_CAPS:
        raise ValueError("unsupported maps api %r" % (api,))
    if not isinstance(method, str) or method.strip().upper() not in _MAPS_HTTP_METHODS:
        raise ValueError("unsupported maps HTTP method %r" % (method,))
    verb = method.strip().upper()
    why = _read_only_refusal(verb, url)
    if why is not None:
        raise ValueError(why)

    clean_url = _validate_maps_url(api, url)
    clean_mask = _validate_maps_field_mask(api, field_mask)

    full_url = clean_url
    if params is not None:
        if not isinstance(params, dict):
            raise ValueError("params must be a dict")
        for pk in params:
            if not isinstance(pk, str) or pk.strip().lower() == "key":
                raise ValueError("API key must never be sent in a URL")
        if params:
            qs = _urlencode(params, doseq=True)
            full_url = "%s%s%s" % (clean_url, "&" if "?" in clean_url else "?", qs)

    data: bytes | None = None
    if body is not None:
        if not isinstance(body, (dict, list)):
            raise ValueError("body must be a dict or list")
        try:
            data = _json_dumps(body).encode("utf-8")
        except (TypeError, ValueError) as e:
            raise ValueError("body must be JSON-serializable") from e

    api_key = _read_maps_key()
    if not api_key:
        return 0, {"error": "no_key"}

    cap = _maps_daily_cap(clean_connector, api)
    cost = _maps_call_cost(api, body)
    day = _maps_today()
    if not _maps_reserve_quota(clean_connector, api, day, cost, cap):
        return 0, {"error": "daily_cap"}

    budget = _clamp_connector_timeout(timeout_s)
    connect_timeout = min(float(_CONNECTOR_CONNECT_TIMEOUT), budget)
    read_timeout = min(float(_CONNECTOR_READ_TIMEOUT), budget)

    headers = {
        "X-Goog-Api-Key": api_key,
        "Accept": "application/json",
    }
    if clean_mask:
        headers["X-Goog-FieldMask"] = clean_mask
    if data is not None:
        headers["Content-Type"] = "application/json"

    try:
        status, _resp_headers, raw = _MAPS_HTTP(verb, full_url, headers, data, connect_timeout, read_timeout)
    except Exception as exc:  # noqa: BLE001
        if _is_timeout(exc):
            return 0, {"error": "timeout"}
        return 0, {"error": "maps_http"}

    parsed: dict | list | None = None
    if raw and raw.strip():
        try:
            parsed = _json_loads(raw.decode("utf-8", errors="replace"))
        except ValueError:
            parsed = None
    parsed = _scrub_secrets(parsed, [api_key])
    return int(status), parsed
