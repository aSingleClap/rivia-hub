# rivia_appkit.py (core): the ONLY Rivia module an app under tablet/apps/ may import.
#
# Apps are plug-and-play tool folders. The kit gives each app a narrow, safe door to:
#   - its own private data folder under ~/rivia/apps/<name>/ (mode 700, created on first use)
#   - its own sqlite databases inside that folder (file mode 600)
#   - read-only check of its own switch ("app.<name>")
#   - New York time helpers (rivia_time)
#   - standard ok/fail tool reply builders
#   - authenticated Google API calls for declared scopes (apps never see a token)
#
# Safety boundary: this module binds only the specific functions it uses (never whole Rivia
# modules) and exposes no state writes outside ~/rivia/apps/<name>/, no switch writes, no
# skill changes, no access to tokens or ~/.rivia, and nothing that touches her mood.
from datetime import datetime
from os import (
    O_CREAT as _O_CREAT,
    O_RDWR as _O_RDWR,
    chmod as _chmod,
    close as _os_close,
    environ as _environ,
    makedirs as _makedirs,
    open as _os_open,
)
from os.path import (
    abspath as _abspath,
    dirname as _dirname,
    expanduser as _expanduser,
    join as _join,
)
from re import IGNORECASE as _IGNORECASE, compile as _re_compile
from sqlite3 import Connection as _Connection, connect as _sqlite_connect

from rivia_google import app_api_request as _google_api_request
from rivia_time import day_key as _day_key, dt as _dt, now_s as _now_s
from rivia_toggles import runs as _runs

APP_NAME_RE = _re_compile(r"^[a-z0-9_]{2,24}$")
_DB_NAME_RE = _re_compile(r"^[a-z0-9_]{1,40}\.db$")
_SECRET_WORD_RE = _re_compile(r"(token|secret|credential)", _IGNORECASE)


def _check_app_name(name: str) -> str:
    if not isinstance(name, str) or not APP_NAME_RE.match(name):
        raise ValueError("invalid app name %r (must be 2-24 lowercase letters, digits or underscores)" % (name,))
    return name


def _rivia_root() -> str:
    return _expanduser(_environ.get("RIVIA_DIR", "~/rivia"))


def app_dir(name: str) -> str:
    """Return this app's data folder (~/rivia/apps/<name>/), creating it with mode 700 on first use."""
    clean = _check_app_name(name)
    apps_root = _join(_rivia_root(), "apps")
    folder = _join(apps_root, clean)
    _makedirs(apps_root, mode=0o700, exist_ok=True)
    _makedirs(folder, mode=0o700, exist_ok=True)
    _chmod(folder, 0o700)
    return folder


def open_db(name: str, filename: str | None = None) -> _Connection:
    """Open a sqlite database inside ~/rivia/apps/<name>/ (file mode 600, default '<name>.db')."""
    clean = _check_app_name(name)
    fname = ("%s.db" % clean) if filename is None else filename
    if (
        not isinstance(fname, str)
        or not _DB_NAME_RE.match(fname)
        or ".." in fname
        or "/" in fname
        or "\\" in fname
        or _SECRET_WORD_RE.search(fname)
    ):
        raise ValueError("invalid app database filename %r" % (fname,))
    folder = app_dir(clean)
    db_path = _join(folder, fname)
    if _dirname(_abspath(db_path)) != _abspath(folder):
        raise ValueError("database path escapes app data folder: %r" % (fname,))
    fd = _os_open(db_path, _O_CREAT | _O_RDWR, 0o600)
    _os_close(fd)
    _chmod(db_path, 0o600)
    con = _sqlite_connect(db_path, timeout=10, isolation_level=None)
    _chmod(db_path, 0o600)
    return con


def switch_on(name: str) -> bool:
    """Read-only check: True when this app's switch ('app.<name>') is currently running."""
    clean = _check_app_name(name)
    return bool(_runs("app.%s" % clean))


def now() -> datetime:
    """Current time in New York (America/New_York), via rivia_time."""
    return _dt(_now_s())


def today() -> str:
    """Today's date in New York (YYYY-MM-DD), via rivia_time."""
    return _day_key(_now_s())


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


def google_request(
    app: str,
    method: str,
    url: str,
    *,
    params: dict | None = None,
    body: dict | list | None = None,
    scopes: list[str] | tuple[str, ...],
    timeout_s: float | None = None,
) -> tuple[int, dict | list | None]:
    """Authenticated Google API request for an app's declared scopes (never returns or logs a token).

    URL must start with https://www.googleapis.com/ (never /drive/ or /upload/drive/).
    Scopes must be declared in this app's manifest google_scopes, and app must match the
    currently running app tool. Never raises; returns (status, json_or_None).
    timeout_s is the overall deadline for this one request (default and max 20 s, min 1 s; clamped).
    """
    try:
        clean = _check_app_name(app)
    except ValueError:
        return 0, fail("bad_app", "invalid app name")
    return _google_api_request(clean, method, url, params=params, body=body, scopes=scopes, timeout_s=timeout_s)
