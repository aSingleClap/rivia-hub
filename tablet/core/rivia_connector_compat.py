# rivia_connector_compat.py (core): Phase-1 backward-compatibility layer for the Connector rename.
#
# Single source of truth for every old <-> new name mapping, old-route translation, switch-id boundary
# translation, legacy env var fallback, legacy stored-key reading, and data-folder fallback.
# Nothing outside this module hard-codes an old connector-sense "app"/"apps"/"plugin" name.
# Removed in Phase 2 once the updated phone app is published.
import asyncio
import functools
import inspect
import json
import os

# ---------- Legacy constants (all old names live ONLY here) ----------

NEW_ENV_ENABLED = "RIVIA_CONNECTORS"
LEGACY_ENV_ENABLED = "RIVIA_APPS"
NEW_ENV_DIR = "RIVIA_CONNECTORS_DIR"
LEGACY_ENV_DIR = "RIVIA_APPS_DIR"

NEW_DATA_SUBDIR = "connectors"
LEGACY_DATA_SUBDIR = "apps"

NEW_SWITCH_PREFIX = "connector."
LEGACY_SWITCH_PREFIX = "app."

SETTINGS_FILE_NAME = "apps_settings.json"
SETTINGS_LOG_NAME = "apps_settings_edits.jsonl"
NEW_SETTINGS_KEY = "connectors"
LEGACY_SETTINGS_KEY = "apps"

NEW_OWNER_KEY = "connector"
LEGACY_OWNER_KEY = "plugin"
LEGACY_META_KEY = "app"
LEGACY_PENDING_TABLE = "app_pending"
LEGACY_ARG_ERRORS = frozenset({"unknown_plugin"})

LEGACY_SCREEN_PATH = "/phone/v1/screens/apps"
LEGACY_PENDING_PATH = "/phone/v1/screens/apps/pending"
LEGACY_SETTINGS_PATH = "/phone/v1/settings/apps"
LEGACY_CONFIRM_PATH = "/phone/v1/settings/apps/confirm"
LEGACY_TAINT_PATH = "/phone/v1/settings/apps/taint"
LEGACY_RULES_SCREEN_PATH = "/phone/v1/screens/plugin_rules"
LEGACY_RULES_SETTINGS_PATH = "/phone/v1/settings/plugin_rules"
LEGACY_RULES_SUGGESTION_PATH = "/phone/v1/settings/plugin_rules/suggestion"

ALL_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]

LEGACY_ROUTE_MAP = (
    (LEGACY_SCREEN_PATH, ("GET",), "rivia_connector_compat.legacy_screen"),
    (LEGACY_PENDING_PATH, ("GET",), "rivia_connector_compat.legacy_pending"),
    (LEGACY_RULES_SCREEN_PATH, ("GET",), "rivia_connector_compat.legacy_rules_screen"),
    (LEGACY_SETTINGS_PATH, ("POST",), "rivia_connector_compat.legacy_settings"),
    (LEGACY_CONFIRM_PATH, ("POST",), "rivia_connector_compat.legacy_confirm"),
    (LEGACY_TAINT_PATH, ("POST",), "rivia_connector_compat.legacy_taint"),
    (LEGACY_RULES_SETTINGS_PATH, ("POST",), "rivia_connector_compat.legacy_rules_settings"),
    (LEGACY_RULES_SUGGESTION_PATH, ("POST",), "rivia_connector_compat.legacy_rules_suggestion"),
)


# ---------- Env var fallbacks (spec 3.2) ----------

def env_enabled_raw(new_name: str = NEW_ENV_ENABLED) -> str:
    """Read new env flag, falling back to legacy RIVIA_APPS when the new one is unset."""
    val = os.environ.get(new_name)
    if val is not None:
        return val
    legacy = os.environ.get(LEGACY_ENV_ENABLED)
    if legacy is not None:
        return legacy
    return "1"


def env_enabled_allows(new_name: str = NEW_ENV_ENABLED) -> bool:
    return env_enabled_raw(new_name).strip().lower() not in ("0", "false", "off", "no")


def env_dir(new_name: str = NEW_ENV_DIR) -> str | None:
    """Read new connectors-dir env var, falling back to legacy RIVIA_APPS_DIR when unset."""
    val = os.environ.get(new_name)
    if val is not None:
        return os.path.expanduser(val)
    legacy = os.environ.get(LEGACY_ENV_DIR)
    if legacy:
        return os.path.expanduser(legacy)
    return None


# ---------- Data folder fallback (spec 5.2) ----------

def existing_data_dir(rivia_root: str, name: str) -> str | None:
    """Return existing <RIVIA_DIR>/connectors/<name> if present, else <RIVIA_DIR>/apps/<name>, else None."""
    for sub in (NEW_DATA_SUBDIR, LEGACY_DATA_SUBDIR):
        folder = os.path.join(rivia_root, sub, name)
        if os.path.isdir(folder) and not os.path.islink(folder):
            return folder
    return None


def resolve_data_dir(rivia_root: str, name: str, *, create: bool = False) -> str:
    """Resolve connector data folder: <RIVIA_DIR>/connectors/<name>, falling back to <RIVIA_DIR>/apps/<name>
    when the new folder is missing and the old one exists. Creates only the new folder when create=True."""
    found = existing_data_dir(rivia_root, name)
    if found is not None:
        return found
    new_root = os.path.join(rivia_root, NEW_DATA_SUBDIR)
    new_dir = os.path.join(new_root, name)
    if create:
        os.makedirs(new_root, mode=0o700, exist_ok=True)
        os.makedirs(new_dir, mode=0o700, exist_ok=True)
        os.chmod(new_dir, 0o700)
    return new_dir


def resolve_data_file(rivia_root: str, name: str, filename: str) -> str:
    """Resolve a file within the same folder used for all of this connector's data."""
    return os.path.join(resolve_data_dir(rivia_root, name), filename)


def existing_data_roots(rivia_root: str) -> list[str]:
    """Both data root directories (new first, legacy second) for read-only discovery."""
    return [
        os.path.join(rivia_root, NEW_DATA_SUBDIR),
        os.path.join(rivia_root, LEGACY_DATA_SUBDIR),
    ]


# ---------- Switch ID translation (spec 3.2, 4, 5.1) ----------

def is_legacy_switch_id(sid) -> bool:
    return isinstance(sid, str) and sid.startswith(LEGACY_SWITCH_PREFIX) and len(sid) > len(LEGACY_SWITCH_PREFIX)


def switch_id_to_new(sid):
    if is_legacy_switch_id(sid):
        return NEW_SWITCH_PREFIX + sid[len(LEGACY_SWITCH_PREFIX):]
    return sid


def switch_id_to_old(sid):
    if isinstance(sid, str) and sid.startswith(NEW_SWITCH_PREFIX) and len(sid) > len(NEW_SWITCH_PREFIX):
        return LEGACY_SWITCH_PREFIX + sid[len(NEW_SWITCH_PREFIX):]
    return sid


def _legacy_switch_title(title: str) -> str:
    return title.removesuffix(" connector") + " app" if title.endswith(" connector") else title


def _legacy_toggle_reason(reason):
    if not isinstance(reason, str):
        return reason
    for start, end in (("Off because ", " is off"), ("Waiting: ", " is off"), ("Turn ", " on first")):
        if reason.startswith(start):
            title, sep, tail = reason[len(start):].partition(end)
            if sep:
                return start + _legacy_switch_title(title) + sep + tail
    if reason == "Off by env flag %s; needs a restart" % NEW_ENV_ENABLED:
        return "Off by env flag %s; needs a restart" % LEGACY_ENV_ENABLED
    return reason


def toggle_error_for_phone(code: str, message: str, sent_id) -> str:
    if code == "unknown_id":
        return "there's no piece called %s" % sent_id
    return _legacy_toggle_reason(message)


def toggles_view_for_phone(view: dict) -> dict:
    """Translate connector.<name> switch ids to app.<name> at the phone /screens/toggles boundary."""
    if not isinstance(view, dict):
        return view
    out = dict(view)
    if isinstance(view.get("problems"), list):
        prefix = "the switches file has unknown switch id(s) ("
        problems = []
        for problem in view["problems"]:
            if isinstance(problem, str) and problem.startswith(prefix):
                names, sep, tail = problem[len(prefix):].rpartition("), which")
                if sep:
                    problem = prefix + ", ".join(sorted(switch_id_to_old(sid) for sid in names.split(", "))) + sep + tail
            problems.append(problem)
        out["problems"] = problems
    pieces = view.get("pieces")
    if isinstance(pieces, list):
        new_pieces = []
        for p in pieces:
            if not isinstance(p, dict):
                new_pieces.append(p)
                continue
            item = dict(p)
            item["id"] = switch_id_to_old(item.get("id"))
            if item["id"] != p.get("id") and isinstance(item.get("title"), str):
                item["title"] = _legacy_switch_title(item["title"])
            if "why" in item:
                item["why"] = _legacy_toggle_reason(item["why"])
            if isinstance(item.get("needs"), list):
                item["needs"] = [
                    {**n, "id": switch_id_to_old(n.get("id"))} if isinstance(n, dict) else n
                    for n in item["needs"]
                ]
            if isinstance(item.get("needed_by"), list):
                item["needed_by"] = [
                    {**n, "id": switch_id_to_old(n.get("id"))} if isinstance(n, dict) else n
                    for n in item["needed_by"]
                ]
            if isinstance(item.get("would_also_turn_off"), list):
                item["would_also_turn_off"] = [switch_id_to_old(x) for x in item["would_also_turn_off"]]
            new_pieces.append(item)
        out["pieces"] = new_pieces
    return out


def switches_map_for_phone(smap: dict) -> dict:
    """Translate connector.<name> keys to app.<name> for /phone/v1/ping switches map."""
    if not isinstance(smap, dict):
        return smap
    return {switch_id_to_old(k): v for k, v in smap.items()}


# ---------- Stored-key helpers (spec 3.4, 3.8, 5.1) ----------

def read_settings_map(raw: dict) -> dict | None:
    """Read connectors map from apps_settings.json accepting new 'connectors' and/or legacy 'apps' key.
    Returns None if raw does not have a valid dict under either key."""
    if not isinstance(raw, dict):
        return None
    has_new = NEW_SETTINGS_KEY in raw
    has_old = LEGACY_SETTINGS_KEY in raw
    if not has_new and not has_old:
        return None
    if has_new and not isinstance(raw[NEW_SETTINGS_KEY], dict):
        return None
    if has_old and not isinstance(raw[LEGACY_SETTINGS_KEY], dict):
        return None
    out = {}
    if has_old:
        for k, v in raw[LEGACY_SETTINGS_KEY].items():
            if isinstance(k, str) and isinstance(v, dict):
                out[k] = dict(v)
    if has_new:
        for k, v in raw[NEW_SETTINGS_KEY].items():
            if isinstance(k, str) and isinstance(v, dict):
                out[k] = dict(v)
    return out


def normalize_depend_kind(kind: str) -> str:
    if kind == LEGACY_OWNER_KEY:
        return NEW_OWNER_KEY
    return kind


def is_accepted_depend_kind(kind: str, new_kinds) -> bool:
    return kind in new_kinds or kind == LEGACY_OWNER_KEY


def read_owner_field(meta: dict) -> tuple[bool, object, str | None]:
    """Read 'connector' (or legacy 'plugin' when 'connector' is missing) from skill.json / routine.json.
    Returns (present, value, error_or_None)."""
    has_new = NEW_OWNER_KEY in meta
    has_old = LEGACY_OWNER_KEY in meta
    if has_new:
        return True, meta[NEW_OWNER_KEY], None
    if has_old:
        return True, meta[LEGACY_OWNER_KEY], None
    return False, None, None


def check_owner_schema_keys(
    keys: set[str],
    required: frozenset[str],
    optional: frozenset[str] = frozenset(),
) -> tuple[list[str], list[str]]:
    """Compute (missing, extra) keys for skill.json / routine.json, treating legacy 'plugin' as satisfying 'connector'."""
    effective = set(keys)
    if LEGACY_OWNER_KEY in effective:
        effective.remove(LEGACY_OWNER_KEY)
        effective.add(NEW_OWNER_KEY)
    missing = sorted(required - effective)
    extra = sorted(effective - (required | optional))
    return missing, extra


def meta_connector(meta: dict) -> str | None:
    """Read connector name from a today.db tool row's meta dict ('connector', falling back to legacy 'app')."""
    if not isinstance(meta, dict):
        return None
    val = meta.get(NEW_OWNER_KEY)
    if isinstance(val, str) and val.strip():
        return val.strip()
    old = meta.get(LEGACY_META_KEY)
    if isinstance(old, str) and old.strip():
        return old.strip()
    return None


def needs_google_permission_reply(connector_name: str, scopes, say: str) -> dict:
    """Build the needs_google_permission reply keeping 'app' (for current phone app) and adding 'connector'."""
    return {
        "ok": True,
        "status": "needs_google_permission",
        "connector": connector_name,
        "app": connector_name,
        "scopes": list(scopes) if isinstance(scopes, (list, tuple)) else [],
        "say": say,
    }


# ---------- Gemini MCP tool parameter alias (spec 3.5) ----------

def accept_legacy_owner_arg(fn):
    """Wrap a registry tool function whose parameter is 'connector' so it also accepts legacy keyword 'plugin'.
    Updates __signature__ and __annotations__ so FastMCP accepts either 'connector' or 'plugin'."""
    sig = inspect.signature(fn)
    params = list(sig.parameters.values())
    conn_idx = None
    for i, p in enumerate(params):
        if p.name == NEW_OWNER_KEY:
            conn_idx = i
            break
    if conn_idx is None:
        return fn

    # Make connector optional (default None) if it was required, and any subsequent required params default to None
    # so Python/FastMCP allows passing only plugin=... without connector=...
    new_params = []
    seen_default = False
    for i, p in enumerate(params):
        if i == conn_idx:
            if p.default is inspect.Parameter.empty:
                p = p.replace(default=None)
            seen_default = True
            new_params.append(p)
        elif seen_default and p.default is inspect.Parameter.empty and p.kind in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        ):
            new_params.append(p.replace(default=None))
        else:
            if p.default is not inspect.Parameter.empty:
                seen_default = True
            new_params.append(p)

    new_params.append(
        inspect.Parameter(
            LEGACY_OWNER_KEY,
            inspect.Parameter.KEYWORD_ONLY,
            default=None,
            annotation=str | None,
        )
    )
    new_sig = sig.replace(parameters=new_params)

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        has_legacy = LEGACY_OWNER_KEY in kwargs
        legacy_val = kwargs.pop(LEGACY_OWNER_KEY, None)
        if has_legacy and legacy_val is not None:
            # Check whether connector was supplied positionally or by keyword.
            if len(args) > conn_idx:
                pos_val = args[conn_idx]
                if pos_val is not None and pos_val != legacy_val:
                    return {
                        "ok": False,
                        "code": "bad_request",
                        "error": "send connector (not both connector and plugin)",
                    }
                if pos_val is None:
                    args = args[:conn_idx] + (legacy_val,) + args[conn_idx + 1:]
            else:
                kw_val = kwargs.get(NEW_OWNER_KEY)
                if kw_val is not None and kw_val != legacy_val:
                    return {
                        "ok": False,
                        "code": "bad_request",
                        "error": "send connector (not both connector and plugin)",
                    }
                kwargs[NEW_OWNER_KEY] = legacy_val
        return fn(*args, **kwargs)

    wrapper.__signature__ = new_sig
    ann = dict(getattr(fn, "__annotations__", {}) or {})
    ann[LEGACY_OWNER_KEY] = str | None
    if NEW_OWNER_KEY in ann and ann[NEW_OWNER_KEY] is str:
        ann[NEW_OWNER_KEY] = str | None
    if hasattr(wrapper, "__annotate__"):
        # Python 3.14+ (PEP 649): functools.wraps copies __annotate__, not __annotations__.
        wrapper.__annotate__ = lambda _fmt, _ann=dict(ann): dict(_ann)
    else:
        wrapper.__annotations__ = ann
    return wrapper


# ---------- Old-route translation helpers (spec 4) ----------

def _err(status: int, code: str, msg: str):
    from starlette.responses import JSONResponse
    return JSONResponse({"ok": False, "code": code, "error": msg}, status_code=status)


def _translate_missing_item(text: str) -> str:
    if isinstance(text, str) and text.startswith("connector "):
        return "plugin " + text[len("connector "):]
    return text


def _translate_depends_item(dep: dict) -> dict:
    if isinstance(dep, dict) and NEW_OWNER_KEY in dep:
        return {LEGACY_OWNER_KEY: dep[NEW_OWNER_KEY]}
    return dict(dep) if isinstance(dep, dict) else dep


def _legacy_load_error(message):
    if isinstance(message, str) and message.startswith("ValueError: "):
        message = message.replace("ValueError: bad connector name ", "ValueError: bad app name ", 1)
        message = message.replace("file inside the connector folder", "file inside the app folder", 1)
        message = message.replace("exactly one of: connector, tool, skill, routine",
                                  "exactly one of: plugin, tool, skill, routine", 1)
    return message


def legacy_screen_payload(data: dict) -> dict:
    """Translate GET /phone/v1/screens/connectors payload -> legacy /phone/v1/screens/apps shape."""
    items = []
    for item in data.get("connectors") or ():
        row = dict(item)
        sw = row.get("switch")
        if isinstance(sw, dict):
            row["switch"] = {**sw, "id": switch_id_to_old(sw.get("id"))}
        if isinstance(row.get("depends"), list):
            row["depends"] = [_translate_depends_item(d) for d in row["depends"]]
        if isinstance(row.get("missing"), list):
            row["missing"] = [_translate_missing_item(m) for m in row["missing"]]
        if "error" in row:
            row["error"] = _legacy_load_error(row["error"])
        items.append(row)
    return {
        "ok": bool(data.get("ok", True)),
        "apps": items,
        "pending_count": data.get("pending_count", 0),
    }


def legacy_pending_payload(items: list[dict]) -> dict:
    """Translate pending items list -> legacy /phone/v1/screens/apps/pending shape."""
    out = [_legacy_owner_payload(item, LEGACY_META_KEY) for item in items or ()]
    return {"ok": True, "pending": out}


def _translate_settings_error(reply: dict) -> dict:
    out = dict(reply)
    if out.get("code") == "unknown_connector":
        out["code"] = "unknown_app"
    msg = out.get("error")
    if isinstance(msg, str):
        msg = msg.replace("no loaded connector called ", "no loaded app called ")
        msg = msg.replace("send a valid connector name", "send a valid app name")
        msg = msg.replace("send connector and either ", "send app and either ")
        msg = msg.replace("can change connector settings", "can change app settings")
        if msg.startswith("connector ") and " has no tool called " in msg:
            msg = "app " + msg[len("connector "):]
        out["error"] = msg
    return out


def legacy_handle_settings(body, new_handler) -> tuple[int, dict]:
    """Translate POST /phone/v1/settings/apps request/response to/from new handle_settings."""
    if not isinstance(body, dict) or LEGACY_META_KEY not in body or NEW_OWNER_KEY in body:
        return 400, {
            "ok": False,
            "code": "bad_request",
            "error": "send app and either remember (none, note, or details) or tool + unlocked (true or false)",
        }
    translated_body = dict(body)
    translated_body[NEW_OWNER_KEY] = translated_body.pop(LEGACY_META_KEY)
    status, reply = new_handler(translated_body)
    if status == 200 and isinstance(reply, dict):
        return 200, _legacy_owner_payload(reply, LEGACY_META_KEY)
    return status, _translate_settings_error(reply)


def legacy_handle_confirm(body, new_handler) -> tuple[int, dict]:
    """Translate POST /phone/v1/settings/apps/confirm response from new handle_confirm."""
    status, reply = new_handler(body)
    if not isinstance(reply, dict):
        return status, reply
    out = dict(reply)
    if status != 200:
        msg = out.get("error")
        if isinstance(msg, str):
            if out.get("code") == "switched_off":
                msg = msg.replace("connector is switched off or not loaded", "app is switched off or not loaded")
            elif out.get("code") == "needs":
                name, sep, missing = msg.partition(" needs ")
                if sep:
                    msg = name + sep + ", ".join(_translate_missing_item(item) for item in missing.split(", "))
            out["error"] = msg
    return status, out


def _owner_to_legacy_plugin(obj: dict) -> str:
    if obj.get("builtin") is True or obj.get(NEW_OWNER_KEY) is None:
        return "rivia"
    return str(obj[NEW_OWNER_KEY])


def _legacy_owner_payload(obj: dict, key: str) -> dict:
    """Replace the owner field in place in the wire key order."""
    owner = _owner_to_legacy_plugin(obj) if key == LEGACY_OWNER_KEY else obj.get(NEW_OWNER_KEY)
    return {
        key if k == NEW_OWNER_KEY else k: owner if k == NEW_OWNER_KEY else value
        for k, value in obj.items() if k != "builtin"
    }


def _translate_rules_error(status: int, code: str, msg: str) -> tuple[int, dict]:
    new_code = "unknown_plugin" if code == "unknown_connector" else code
    new_msg = msg
    if isinstance(new_msg, str):
        new_msg = new_msg.replace("unknown connector ", "unknown plugin ")
        new_msg = new_msg.replace("connector must be 2-24", "plugin must be 2-24")
        new_msg = new_msg.replace("does not belong to connector ", "does not belong to plugin ")
        new_msg = new_msg.replace("needs_confirm applies only to a connector acting tool",
                                  "needs_confirm applies only to an app acting tool")
        new_msg = new_msg.replace("connector query parameter", "plugin query parameter")
        new_msg = new_msg.replace("with action and connector", "with action and plugin")
        new_msg = new_msg.replace("send action and connector", "send action and plugin")
        new_msg = new_msg.replace("send only connector, id and decision", "send only plugin, id and decision")
        if new_msg.startswith("connector ") and " already has " in new_msg:
            new_msg = "plugin " + new_msg[len("connector "):]
    return status, {"ok": False, "code": new_code, "error": new_msg}


def legacy_rules_screen_payload(data: dict) -> dict:
    """Translate rules.screen_view() payload -> legacy /phone/v1/screens/plugin_rules shape."""
    if "connectors" in data:
        plugins = []
        for item in data["connectors"]:
            plugins.append({
                LEGACY_OWNER_KEY: _owner_to_legacy_plugin(item),
                "hard": item["hard"],
                "soft": item["soft"],
                "pending": item["pending"],
            })
        return {"ok": True, "plugins": plugins}
    return {
        "ok": True,
        LEGACY_OWNER_KEY: _owner_to_legacy_plugin(data),
        "rules": data["rules"],
        "suggestions": data["suggestions"],
        "log": data["log"],
    }


def legacy_handle_rules_settings(body, new_handler, *, door, now=None) -> tuple[int, dict]:
    """Translate POST /phone/v1/settings/plugin_rules request/response to/from new handler."""
    if door != "app_button":
        return 403, {"ok": False, "code": "not_allowed", "error": "only Jordan's app can change rules"}
    if not isinstance(body, dict):
        return 400, {"ok": False, "code": "bad_request", "error": "send a JSON object with action and plugin"}
    allowed = {"action", LEGACY_OWNER_KEY, "id", "kind", "text", "check", "note"}
    extra = sorted(set(body) - allowed)
    if extra:
        return 400, {"ok": False, "code": "bad_request", "error": "unknown key(s): %s" % ", ".join(extra)}
    if "action" not in body or LEGACY_OWNER_KEY not in body:
        return 400, {"ok": False, "code": "bad_request", "error": "send action and plugin"}
    translated = dict(body)
    translated[NEW_OWNER_KEY] = translated.pop(LEGACY_OWNER_KEY)
    status, reply = new_handler(translated, door=door, now=now)
    if status == 200 and isinstance(reply, dict):
        return 200, _legacy_owner_payload(reply, LEGACY_OWNER_KEY)
    return _translate_rules_error(status, reply.get("code", "bad_request"), reply.get("error", ""))


def legacy_handle_rules_suggestion(body, new_handler, *, door, now=None) -> tuple[int, dict]:
    """Translate POST /phone/v1/settings/plugin_rules/suggestion request/response to/from new handler."""
    if door != "app_button":
        return 403, {"ok": False, "code": "not_allowed", "error": "only Jordan's app can decide rule suggestions"}
    if not isinstance(body, dict) or set(body) != {LEGACY_OWNER_KEY, "id", "decision"}:
        return 400, {
            "ok": False,
            "code": "bad_request",
            "error": "send only plugin, id and decision (accept or decline)",
        }
    translated = dict(body)
    translated[NEW_OWNER_KEY] = translated.pop(LEGACY_OWNER_KEY)
    status, reply = new_handler(translated, door=door, now=now)
    if status == 200 and isinstance(reply, dict):
        return 200, _legacy_owner_payload(reply, LEGACY_OWNER_KEY)
    return _translate_rules_error(status, reply.get("code", "bad_request"), reply.get("error", ""))


async def legacy_screen(request):
    from starlette.responses import JSONResponse
    import rivia_connectors as connectors

    if request.method not in ("GET", "HEAD"):
        return _err(405, "method_not_allowed", "use GET")
    try:
        data = await asyncio.to_thread(connectors.screen_view)
        return JSONResponse(legacy_screen_payload(data))
    except Exception as e:  # noqa: BLE001
        return _err(500, "internal", type(e).__name__)


async def legacy_pending(request):
    from starlette.responses import JSONResponse
    import rivia_connectors as connectors

    if request.method not in ("GET", "HEAD"):
        return _err(405, "method_not_allowed", "use GET")
    try:
        items = await asyncio.to_thread(connectors.list_pending)
        return JSONResponse(legacy_pending_payload(items))
    except Exception as e:  # noqa: BLE001
        return _err(500, "internal", type(e).__name__)


async def legacy_settings(request):
    from starlette.responses import JSONResponse
    import rivia_connectors_app as connectors_app_mod

    if request.method != "POST":
        return _err(405, "method_not_allowed", "use POST")
    try:
        raw = await request.body()
        if len(raw) > connectors_app_mod.MAX_BODY:
            return _err(413, "too_big", "body is over %d bytes" % connectors_app_mod.MAX_BODY)
        try:
            body = json.loads(raw or b"null")
        except ValueError:
            return _err(400, "bad_json", "body must be JSON")
        status, reply = await asyncio.to_thread(
            legacy_handle_settings, body, connectors_app_mod.handle_settings
        )
        return JSONResponse(reply, status_code=status)
    except OSError as e:
        return _err(500, "write_failed", "the app setting couldn't be saved (%s); nothing changed" % type(e).__name__)
    except Exception as e:  # noqa: BLE001
        return _err(500, "internal", type(e).__name__)


async def legacy_confirm(request):
    from starlette.responses import JSONResponse
    import rivia_connectors_app as connectors_app_mod

    if request.method != "POST":
        return _err(405, "method_not_allowed", "use POST")
    try:
        raw = await request.body()
        if len(raw) > connectors_app_mod.MAX_BODY:
            return _err(413, "too_big", "body is over %d bytes" % connectors_app_mod.MAX_BODY)
        try:
            body = json.loads(raw or b"null")
        except ValueError:
            return _err(400, "bad_json", "body must be JSON")
        status, reply = await asyncio.to_thread(
            legacy_handle_confirm, body, connectors_app_mod.handle_confirm
        )
        return JSONResponse(reply, status_code=status)
    except Exception as e:  # noqa: BLE001
        return _err(500, "internal", type(e).__name__)


async def legacy_taint(request):
    import rivia_connectors_app as connectors_app_mod
    return await connectors_app_mod.taint(request)


async def legacy_rules_screen(request):
    from starlette.responses import JSONResponse
    import rivia_rules as rules

    if request.method not in ("GET", "HEAD"):
        return _err(405, "method_not_allowed", "use GET")
    try:
        extra_q = sorted(set(request.query_params.keys()) - {LEGACY_OWNER_KEY})
        if extra_q:
            return _err(400, "bad_request", "unknown query parameter(s): %s" % ", ".join(extra_q))
        plugin = None
        if LEGACY_OWNER_KEY in request.query_params:
            raw_p = request.query_params.get(LEGACY_OWNER_KEY)
            if not raw_p or not raw_p.strip():
                return _err(400, "bad_request", "plugin query parameter must not be empty")
            plugin = raw_p.strip()
        data = await asyncio.to_thread(rules.screen_view, plugin)
        return JSONResponse(legacy_rules_screen_payload(data))
    except rules.RuleError as e:
        st, rep = _translate_rules_error(e.status, e.code, str(e))
        return JSONResponse(rep, status_code=st)
    except Exception as e:  # noqa: BLE001
        return _err(500, "internal", type(e).__name__)


async def legacy_rules_settings(request):
    from starlette.responses import JSONResponse
    import rivia_connectors_app as connectors_app_mod

    if request.method != "POST":
        return _err(405, "method_not_allowed", "use POST")
    try:
        raw = await request.body()
        if len(raw) > connectors_app_mod.RULES_MAX_BODY:
            return _err(413, "too_big", "body is over %d bytes" % connectors_app_mod.RULES_MAX_BODY)
        try:
            body = json.loads(raw or b"null")
        except ValueError:
            return _err(400, "bad_json", "body must be JSON")
        status, reply = await asyncio.to_thread(
            legacy_handle_rules_settings,
            body,
            connectors_app_mod.handle_connector_rules_settings,
            door=connectors_app_mod.DOOR,
        )
        return JSONResponse(reply, status_code=status)
    except OSError as e:
        return _err(500, "write_failed", "the rule change couldn't be saved (%s); nothing changed" % type(e).__name__)
    except Exception as e:  # noqa: BLE001
        return _err(500, "internal", type(e).__name__)


async def legacy_rules_suggestion(request):
    from starlette.responses import JSONResponse
    import rivia_connectors_app as connectors_app_mod

    if request.method != "POST":
        return _err(405, "method_not_allowed", "use POST")
    try:
        raw = await request.body()
        if len(raw) > connectors_app_mod.RULES_MAX_BODY:
            return _err(413, "too_big", "body is over %d bytes" % connectors_app_mod.RULES_MAX_BODY)
        try:
            body = json.loads(raw or b"null")
        except ValueError:
            return _err(400, "bad_json", "body must be JSON")
        status, reply = await asyncio.to_thread(
            legacy_handle_rules_suggestion,
            body,
            connectors_app_mod.handle_connector_rules_suggestion,
            door=connectors_app_mod.DOOR,
        )
        return JSONResponse(reply, status_code=status)
    except OSError as e:
        return _err(500, "write_failed", "the suggestion decision couldn't be saved (%s)" % type(e).__name__)
    except Exception as e:  # noqa: BLE001
        return _err(500, "internal", type(e).__name__)


def legacy_routes(_connectors_app_mod=None) -> list:
    """Build Starlette Route objects for all legacy phone routes, delegating to rivia_connectors_app."""
    from starlette.routing import Route

    return [
        Route(LEGACY_SCREEN_PATH, legacy_screen, methods=ALL_METHODS),
        Route(LEGACY_PENDING_PATH, legacy_pending, methods=ALL_METHODS),
        Route(LEGACY_SETTINGS_PATH, legacy_settings, methods=ALL_METHODS),
        Route(LEGACY_CONFIRM_PATH, legacy_confirm, methods=ALL_METHODS),
        Route(LEGACY_TAINT_PATH, legacy_taint, methods=ALL_METHODS),
        Route(LEGACY_RULES_SCREEN_PATH, legacy_rules_screen, methods=ALL_METHODS),
        Route(LEGACY_RULES_SETTINGS_PATH, legacy_rules_settings, methods=ALL_METHODS),
        Route(LEGACY_RULES_SUGGESTION_PATH, legacy_rules_suggestion, methods=ALL_METHODS),
    ]
