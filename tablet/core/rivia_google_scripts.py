# rivia_google_scripts.py (core): the only guard for requests to script.googleapis.com.
#
# Enforces that Rivia's Apps Script connector can only:
#   - POST https://script.googleapis.com/v1/projects with exact {"title", "parentId"} for a file she made (files.db)
#   - GET  https://script.googleapis.com/v1/projects/{scriptId}/content for a script recorded in scripts.db
#   - PUT  the same address with exact two files: the locked appsscript.json manifest (single *.currentonly scope +
#          closed urlFetchWhitelist) and Code.gs passing code_problem().
# Never allows deployments, versions, processes, metrics, scripts.run, standalone projects, query params, or % in path.
from __future__ import annotations

from datetime import datetime
import json
import os
import re
import sqlite3
import urllib.parse
from zoneinfo import ZoneInfo

SCRIPT_HOST = "script.googleapis.com"
SCOPE_SCRIPT_PROJECTS = "https://www.googleapis.com/auth/script.projects"

VALID_KINDS = ("doc", "sheet", "slides")
KIND_OAUTH_SCOPES = {
    "sheet": "https://www.googleapis.com/auth/spreadsheets.currentonly",
    "doc": "https://www.googleapis.com/auth/documents.currentonly",
    "slides": "https://www.googleapis.com/auth/presentations.currentonly",
}
URL_FETCH_WHITELIST = ("https://example.com/rivia-none/",)

MAX_TITLE_CHARS = 200
MAX_CODE_CHARS = 20_000
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,128}\Z")

BANNED_WORDS = (
    "UrlFetchApp",
    "GmailApp",
    "MailApp",
    "DriveApp",
    "CalendarApp",
    "ContactsApp",
    "ScriptApp",
    "HtmlService",
    "ContentService",
    "CardService",
    "GroupsApp",
    "FormApp",
    "SitesApp",
    "Session",
    "Jdbc",
    "openById",
    "openByUrl",
    "eval",
    "Function",
    "constructor",
    "globalThis",
    "WebAssembly",
    "import",
    "require",
    "__proto__",
)
_BANNED_WORD_RE = re.compile(
    r"(?<![A-Za-z0-9_$])(?:" + "|".join(re.escape(w) for w in BANNED_WORDS) + r")(?![A-Za-z0-9_$])"
)
_THIS_BRACKET_RE = re.compile(r"(?<![A-Za-z0-9_$])this\s*\[")
# The file itself can fetch from the web: a formula (IMPORTXML, IMAGE ...) or a picture with a web address would send
# his cells out inside that address, past oauthScopes and urlFetchWhitelist. Sheets reads formula names in any case.
_FETCHES_WEB_RE = re.compile(
    r"https?:"
    r"|(?<![A-Za-z0-9_$])(?:IMPORT(?:XML|HTML|DATA|FEED|RANGE)|WEBSERVICE|insertImage|newCellImage|setSourceUrl"
    r"|setPictureFill|replaceAllShapesWithImage|insertVideo)(?![A-Za-z0-9_$])"
    r"|(?<![A-Za-z0-9_$])IMAGE\s*\(",
    re.IGNORECASE,
)
_CODED_LETTER_RE = re.compile(r"\\[ux]")          # \u0055rlFetchApp is UrlFetchApp to JavaScript
_IDENT_RE = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")
_BEFORE_PATTERN = frozenset("(,=:[!&|?{;+-*%~^<>")   # after one of these (or at the start) a "/" opens a search pattern
_WORDS_BEFORE_PATTERN = frozenset({"return", "typeof", "case", "in", "of", "void", "throw", "else", "do"})

# Functions Google runs by itself, in the order the card names them.
TRIGGERS = ("onOpen", "onEdit", "onSelectionChange")


def _tablet_timezone() -> str:
    """Return the tablet's IANA time zone name, defaulting to America/New_York when unknown."""
    tz = datetime.now().astimezone().tzinfo
    key = getattr(tz, "key", None)
    if isinstance(key, str) and key and "/" in key:
        try:
            ZoneInfo(key)
            return key
        except Exception:  # noqa: BLE001
            pass
    try:
        import rivia_time
        rkey = getattr(getattr(rivia_time, "TZ", None), "key", None)
        if isinstance(rkey, str) and rkey:
            return rkey
    except Exception:  # noqa: BLE001
        pass
    return "America/New_York"


def script_manifest(kind: str) -> dict:
    """Return the exact locked appsscript.json manifest dict for a doc, sheet, or slides file."""
    if kind not in KIND_OAUTH_SCOPES:
        raise ValueError("unknown file kind %r (expected doc, sheet, or slides)" % (kind,))
    return {
        "timeZone": _tablet_timezone(),
        "exceptionLogging": "STACKDRIVER",
        "runtimeVersion": "V8",
        "oauthScopes": [KIND_OAUTH_SCOPES[kind]],
        "urlFetchWhitelist": list(URL_FETCH_WHITELIST),
    }


def extract_top_level_functions(source: str) -> list[str]:
    """Extract top-level `function name(` declarations from JavaScript source, skipping comments and strings."""
    if not isinstance(source, str) or not source:
        return []
    n = len(source)
    i = 0
    depth = 0
    names: list[str] = []
    seen: set[str] = set()
    # Track template literal nesting: each entry is the brace depth at which `${` opened inside a template.
    tpl_depths: list[int] = []
    prev_sig = ""  # last significant non-whitespace char outside comments/strings
    prev_word = ""  # the word prev_sig belongs to, "" when it isn't one

    while i < n:
        ch = source[i]
        # Line comment
        if ch == "/" and i + 1 < n and source[i + 1] == "/":
            i += 2
            while i < n and source[i] != "\n":
                i += 1
            continue
        # Block comment
        if ch == "/" and i + 1 < n and source[i + 1] == "*":
            i += 2
            while i + 1 < n and not (source[i] == "*" and source[i + 1] == "/"):
                i += 1
            i += 2
            continue
        # Search pattern (/["']/g): what is inside is not code, a quote in it opens no string
        if ch == "/" and (not prev_sig or prev_sig in _BEFORE_PATTERN or prev_word in _WORDS_BEFORE_PATTERN):
            i += 1
            in_class = False
            while i < n and source[i] != "\n":
                c2 = source[i]
                if c2 == "\\":
                    i += 2
                    continue
                if c2 == "/" and not in_class:
                    i += 1
                    break
                in_class = (c2 == "[") or (in_class and c2 != "]")
                i += 1
            prev_sig, prev_word = '"', ""
            continue
        # Single or double quoted string
        if ch in ("'", '"'):
            quote = ch
            i += 1
            while i < n:
                c2 = source[i]
                if c2 == "\\":
                    i += 2
                    continue
                if c2 == quote:
                    i += 1
                    break
                i += 1
            prev_sig, prev_word = quote, ""
            continue
        # Template literal
        if ch == "`":
            i += 1
            while i < n:
                c2 = source[i]
                if c2 == "\\":
                    i += 2
                    continue
                if c2 == "$" and i + 1 < n and source[i + 1] == "{":
                    tpl_depths.append(depth)
                    depth += 1
                    i += 2
                    prev_sig, prev_word = "{", ""
                    break
                if c2 == "`":
                    i += 1
                    prev_sig, prev_word = "`", ""
                    break
                i += 1
            continue
        if ch == "{":
            depth += 1
            prev_sig, prev_word = "{", ""
            i += 1
            continue
        if ch == "}":
            if tpl_depths and depth == tpl_depths[-1] + 1:
                depth = tpl_depths.pop()
                i += 1
                # Resume scanning the rest of the enclosing template literal
                while i < n:
                    c2 = source[i]
                    if c2 == "\\":
                        i += 2
                        continue
                    if c2 == "$" and i + 1 < n and source[i + 1] == "{":
                        tpl_depths.append(depth)
                        depth += 1
                        i += 2
                        prev_sig, prev_word = "{", ""
                        break
                    if c2 == "`":
                        i += 1
                        prev_sig, prev_word = "`", ""
                        break
                    i += 1
                continue
            depth = max(0, depth - 1)
            prev_sig, prev_word = "}", ""
            i += 1
            continue
        if ch.isspace():
            i += 1
            continue

        # Identifier or keyword
        m = _IDENT_RE.match(source, i)
        if m:
            word = m.group(0)
            end = m.end()
            if depth == 0 and word == "function" and prev_sig not in ("=", "(", ",", ":", "?", "[", "!", "&", "|", "."):
                j = end
                while j < n and source[j].isspace():
                    j += 1
                nm = _IDENT_RE.match(source, j)
                if nm:
                    k = nm.end()
                    while k < n and source[k].isspace():
                        k += 1
                    if k < n and source[k] == "(":
                        fn_name = nm.group(0)
                        if fn_name not in seen:
                            seen.add(fn_name)
                            names.append(fn_name)
            prev_sig, prev_word = word[-1], word
            i = end
            continue

        prev_sig, prev_word = ch, ""
        i += 1

    return names


def code_problem(source) -> str | None:
    """Validate Apps Script JavaScript source. Returns None when allowed, else one plain sentence."""
    if not isinstance(source, str) or not source.strip():
        return "Script code must be non-empty JavaScript text."
    if "\x00" in source:
        return "Script code contains an invalid character."
    if len(source) > MAX_CODE_CHARS:
        return "Script code is too long; the limit is 20,000 characters."
    if _THIS_BRACKET_RE.search(source):
        return "Script code may not use this[...], because scripts here can only work inside their own file."
    m = _BANNED_WORD_RE.search(source)
    if m:
        return "Script code may not use %s, because scripts here can only work inside their own file." % m.group(0)
    m = _FETCHES_WEB_RE.search(source)
    if m:
        return "Script code may not use %s, because scripts here can't reach the web." % m.group(0).rstrip("( ")
    if _CODED_LETTER_RE.search(source):
        return "Script code may not write letters as \\u or \\x codes; use the letter itself."
    if not extract_top_level_functions(source):
        return "Script code must define at least one top-level function."
    return None


def describe_code(source) -> dict:
    """What the connector needs to know about a script: {"problem": sentence or None, "names": top-level functions,
    "runs": the TRIGGERS in it}. A trigger counts wherever its name stands, so the card can only say too much."""
    text = source if isinstance(source, str) else ""
    words = set(_IDENT_RE.findall(text))
    return {
        "problem": code_problem(source),
        "names": extract_top_level_functions(text),
        "runs": [t for t in TRIGGERS if t in words],
    }


def script_files(kind: str, source: str) -> list[dict]:
    """The two files of a script project, the only content check_call lets through."""
    return [
        {"name": "appsscript", "type": "JSON", "source": json.dumps(script_manifest(kind), indent=2)},
        {"name": "Code", "type": "SERVER_JS", "source": source},
    ]


def _web_link(kind: str, file_id: str) -> str:
    if kind == "doc":
        return "https://docs.google.com/document/d/%s/edit" % file_id
    if kind == "sheet":
        return "https://docs.google.com/spreadsheets/d/%s/edit" % file_id
    return "https://docs.google.com/presentation/d/%s/edit" % file_id


def find_own_file(ref) -> dict | None:
    """Resolve a file Rivia created in files.db by exact id or case-insensitive title (read-only, fail-closed).

    Returns:
      - {"id", "kind", "title", "link"} on a single match
      - {"ambiguous": [{"id", "kind", "title", "link"}, ...]} when several files share the title
      - None when not found or unreadable
    """
    if not isinstance(ref, str) or not ref.strip():
        return None
    needle = ref.strip()
    import rivia_google as google

    db_path = google._files_db_path()
    if not db_path:
        return None
    con = None
    try:
        uri = "file:%s?mode=ro" % urllib.parse.quote(db_path, safe="/:")
        con = sqlite3.connect(uri, uri=True, timeout=5)
        row = con.execute(
            "select id, kind, title, web_link from files where id = ?",
            (needle,),
        ).fetchone()
        if row is not None and row[1] in VALID_KINDS:
            return {
                "id": row[0],
                "kind": row[1],
                "title": row[2],
                "link": row[3] or _web_link(row[1], row[0]),
            }
        matches = con.execute(
            "select id, kind, title, web_link from files "
            "where lower(title) = lower(?) and kind in ('doc', 'sheet', 'slides') "
            "order by updated_at desc, rowid desc",
            (needle,),
        ).fetchall()
        if len(matches) == 1:
            r = matches[0]
            return {
                "id": r[0],
                "kind": r[1],
                "title": r[2],
                "link": r[3] or _web_link(r[1], r[0]),
            }
        if len(matches) > 1:
            return {
                "ambiguous": [
                    {
                        "id": r[0],
                        "kind": r[1],
                        "title": r[2],
                        "link": r[3] or _web_link(r[1], r[0]),
                    }
                    for r in matches[:10]
                ]
            }
        return None
    except Exception:  # noqa: BLE001
        return None
    finally:
        if con is not None:
            try:
                con.close()
            except Exception:  # noqa: BLE001
                pass


def _scripts_db_path() -> str | None:
    """Path to the scripts connector's scripts.db if it exists as a plain file inside its own folder, else None."""
    try:
        import rivia_connector_compat as compat
        root = os.path.expanduser(os.environ.get("RIVIA_DIR", "~/rivia"))
        folder = compat.existing_data_dir(root, "scripts")
        if not folder:
            return None
        path = os.path.join(folder, "scripts.db")
        if os.path.islink(path) or not os.path.isfile(path):
            return None
        if os.path.dirname(os.path.realpath(path)) != os.path.realpath(folder):
            return None
        return path
    except Exception:  # noqa: BLE001
        return None


def _scripts_connector_script_kind(script_id: str) -> str | None:
    """Return file_kind ('doc'|'sheet'|'slides') when script_id exists in scripts.db, else None. Fail-closed."""
    if not isinstance(script_id, str) or not _ID_RE.match(script_id):
        return None
    db_path = _scripts_db_path()
    if not db_path:
        return None
    con = None
    try:
        uri = "file:%s?mode=ro" % urllib.parse.quote(db_path, safe="/:")
        con = sqlite3.connect(uri, uri=True, timeout=5)
        row = con.execute(
            "select file_kind from scripts where script_id = ?",
            (script_id,),
        ).fetchone()
        if row and row[0] in VALID_KINDS:
            return row[0]
        return None
    except Exception:  # noqa: BLE001
        return None
    finally:
        if con is not None:
            try:
                con.close()
            except Exception:  # noqa: BLE001
                pass


def _manifests_equal(parsed, expected: dict) -> bool:
    if type(parsed) is not dict or set(parsed.keys()) != set(expected.keys()):
        return False
    for k, exp_v in expected.items():
        got_v = parsed.get(k)
        if type(got_v) is not type(exp_v):
            return False
        if isinstance(exp_v, list):
            if len(got_v) != len(exp_v):
                return False
            if any(type(a) is not str or a != b for a, b in zip(got_v, exp_v)):
                return False
        elif got_v != exp_v:
            return False
    return True


def _check_post_body(body) -> tuple[str | None, str | None]:
    if type(body) is not dict or set(body.keys()) != {"title", "parentId"}:
        return "bad_body", "POST /v1/projects body must be exactly {'title', 'parentId'}"
    title = body.get("title")
    if type(title) is not str or not title.strip() or len(title) > MAX_TITLE_CHARS or any(ord(ch) < 32 for ch in title):
        return "bad_body", "title must be a plain string of 1 to 200 characters"
    parent_id = body.get("parentId")
    if type(parent_id) is not str or not _ID_RE.match(parent_id):
        return "bad_body", "parentId must be a valid Google file id"
    import rivia_google as google

    if not google._files_connector_owns_id(parent_id, VALID_KINDS):
        return "unknown_file_id", "parentId is not a Google file created by the files connector"
    return None, None


def _check_put_body(body, file_kind: str) -> tuple[str | None, str | None]:
    if type(body) is not dict or set(body.keys()) != {"files"}:
        return "bad_body", "PUT content body must be exactly {'files': [...]}"
    files = body.get("files")
    if type(files) is not list or len(files) != 2:
        return "bad_body", "PUT content must contain exactly two files (appsscript and Code)"

    f_manifest, f_code = files[0], files[1]
    for item in (f_manifest, f_code):
        if type(item) is not dict or set(item.keys()) != {"name", "type", "source"}:
            return "bad_body", "each file entry must have exact keys name, type, and source"

    if f_manifest["name"] != "appsscript" or f_manifest["type"] != "JSON" or type(f_manifest["source"]) is not str:
        return "bad_body", "first file must be appsscript (JSON)"
    try:
        parsed_manifest = json.loads(f_manifest["source"])
    except ValueError:
        return "bad_body", "appsscript source must be valid JSON"
    if not _manifests_equal(parsed_manifest, script_manifest(file_kind)):
        return "bad_body", "appsscript manifest does not match the locked single-file manifest"

    if f_code["name"] != "Code" or f_code["type"] != "SERVER_JS" or type(f_code["source"]) is not str:
        return "bad_body", "second file must be Code (SERVER_JS)"
    prob = code_problem(f_code["source"])
    if prob is not None:
        return "bad_body", prob
    return None, None


def check_call(verb, url, params, body, *, installed) -> tuple[str | None, str | None]:
    """Validate one request to script.googleapis.com before any token is read or HTTP call is sent.

    Returns (None, None) when allowed, else (error_code, message).
    """
    if not installed:
        return "bad_connector", "scripts policy applies only to the installed scripts connector"

    if not isinstance(verb, str) or not verb.strip():
        return "bad_method", "HTTP method is required"
    v = verb.strip().upper()

    import rivia_google as google

    u = google._parse_connector_url(url)
    if u is None or u.hostname != SCRIPT_HOST:
        return "bad_url", "URL must target https://script.googleapis.com/"
    if "%" in u.path:
        return "bad_url", "percent-encoding is not allowed in Apps Script paths"
    if u.query:
        return "bad_url", "query parameters are not allowed on script.googleapis.com"
    if params is not None:
        if not isinstance(params, dict) or len(params) > 0:
            return "bad_url", "query parameters are not allowed on script.googleapis.com"

    parts = u.path.split("/")[1:]
    if parts == ["v1", "projects"]:
        if v != "POST":
            return "bad_method", "only POST is allowed on /v1/projects"
        return _check_post_body(body)

    if len(parts) == 4 and parts[0] == "v1" and parts[1] == "projects" and parts[3] == "content":
        script_id = parts[2]
        if ":" in script_id or not _ID_RE.match(script_id):
            return "bad_url", "invalid Apps Script project id"
        if v not in ("GET", "PUT"):
            return "bad_method", "only GET and PUT are allowed on /v1/projects/{scriptId}/content"
        file_kind = _scripts_connector_script_kind(script_id)
        if file_kind is None:
            return "unknown_script_id", "script id is not recorded in scripts.db"
        if v == "GET":
            if body is not None:
                return "bad_body", "GET requests must not include a body"
            return None, None
        return _check_put_body(body, file_kind)

    return "bad_url", "disallowed Apps Script API path"
