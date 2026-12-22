# rivia_connector_compat.py: pre-rename tablet data, env fallbacks, and MCP argument aliases.
import functools
import inspect
import os

# ---------- Connector names and legacy tablet keys ----------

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


# ---------- Stored switch IDs (spec 5.1) ----------

def is_legacy_switch_id(sid) -> bool:
    return isinstance(sid, str) and sid.startswith(LEGACY_SWITCH_PREFIX) and len(sid) > len(LEGACY_SWITCH_PREFIX)


def switch_id_to_new(sid):
    if is_legacy_switch_id(sid):
        return NEW_SWITCH_PREFIX + sid[len(LEGACY_SWITCH_PREFIX):]
    return sid


def switches_map_for_phone(smap: dict) -> dict:
    """Expose the canonical switch IDs supplied by the ping handler."""
    return smap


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
    """Build the needs_google_permission reply with the connector name."""
    return {
        "ok": True,
        "status": "needs_google_permission",
        "connector": connector_name,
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


def banned_tool_name(name):
    """The hard limit a tool name trips (trust.banned_tool), or None. Kept here so the registry's own text never names
    the trust module (tests/test_hard_limits.py: no registered tool's module can reach the off switch)."""
    import rivia_trust
    return rivia_trust.banned_tool(name)
