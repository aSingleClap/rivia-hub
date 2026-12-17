# rivia_apps.py (core): plug-and-play app discovery, validation, import guard, loader,
# tool wrapper (remember/day-log, acting-tool Confirm flow, Google permission replies),
# pending action store (core.db app_pending), and Apps screen view.
#
# Each app lives in tablet/apps/<name>/ (or $RIVIA_APPS_DIR/<name>/) with a manifest.json and its own
# Python module. load_all() runs from rivia_server.build_doors() before rivia_registry.install_on():
#   1. Validates manifest.json (strict keys, app name, module path, tool names, budgets, kinds, summary_fn).
#   2. Parses every .py in the app folder with ast and refuses any disallowed import BEFORE executing.
#   3. Loads the module via importlib.util.spec_from_file_location under "rivia_app_<name>" (never sys.path).
#   4. Wraps every tool in one loader-made wrapper (functools.wraps, plain sync, same signature) and
#      dry-runs FastMCP registration before touching the registry or toggles.
#   5. Registers the app's off-by-default switch ("app.<name>", layer 10) and each tool in rivia_registry.
#
# Isolation rule: any broken app is skipped, cleaned up, logged once to stderr, and reported in loaded()
# for the Server Hub. Nothing an app does can stop the server.
import ast
import contextvars
import functools
import importlib.util
import inspect
import json
import os
import re
import secrets
import sqlite3
import sys
import time

import rivia_paths
import rivia_store as store
import rivia_agent_pause as agent_pause
import rivia_taint as taint

APP_NAME_RE = re.compile(r"^[a-z0-9_]{2,24}$")
TOOL_NAME_RE = re.compile(r"^[a-z0-9_]{3,64}$")
DEPEND_NAME_RE = re.compile(r"^[a-z0-9_]{1,64}$")
REMEMBER_DEFAULTS = ("details", "note", "none")
MIN_BUDGET_S = 1
MAX_BUDGET_S = 25
MAX_DEPENDS = 20

PENDING_TTL_S = 10 * 60
TAINT_TTL_S = taint.TTL_S
TAINT_SUMMARY_PREFIX = "(after reading email) "
PENDING_KEEP_DAYS = 7
PENDING_MAX_ROWS = 200
RUNNING_STUCK_S = 120
CONFIRM_DOOR = "app_button"
CONFIRM_SAY = "Ask him to tap Confirm on the card in the chat; nothing has changed yet."
GOOGLE_PERM_SAY = "Ask him to approve the Google permission when the app asks."
_DECIDED_STATES_SQL = "('confirmed', 'declined', 'expired', 'failed')"

PENDING_SCHEMA = """
create table if not exists app_pending(
    id text primary key,
    app text not null,
    tool text not null,
    args_json text not null,
    summary text not null,
    created_at real not null,
    expires_at real not null,
    state text not null,
    result_json text,
    decided_at real,
    reported_at real,
    started_at real,
    origin text default 'chat'
);
create index if not exists app_pending_state on app_pending(state, expires_at);
create index if not exists app_pending_created on app_pending(created_at);
"""

# Tracks which app is currently executing inside the loader wrapper or a confirmed run.
_CURRENT_APP: contextvars.ContextVar[str | None] = contextvars.ContextVar("rivia_current_app", default=None)

# Testable clock hook (tests may replace apps.NOW or pass now=... explicitly).
NOW = time.time

# Review tripwire for apps that arrive through reviewed PRs, not a security sandbox.
_TRIPWIRE_CALLS = frozenset({"__import__", "exec", "eval", "compile"})
_TRIPWIRE_LITERALS = (".rivia", "today.db", "dream_archive", "token", "backup-state", "maps.key")

MANIFEST_KEYS = frozenset({
    "name",
    "label",
    "version",
    "description",
    "switch_title",
    "module",
    "remember_default",
    "google_scopes",
    "tools",
})
OPTIONAL_MANIFEST_KEYS = frozenset({"depends"})
DEPEND_KINDS = frozenset({"plugin", "tool", "skill", "routine"})
TOOL_KEYS = frozenset({
    "name",
    "fn",
    "kind",
    "time_budget_s",
    "description",
    "summary",
})
OPTIONAL_TOOL_KEYS = frozenset({"summary_fn", "needs_scopes", "untrusted_output"})

# Cached per-app load results and tool runner records from the most recent load_all() run.
_APPS: list[dict] = []
_TOOL_RUNNERS: dict[str, dict] = {}


def _taint_now(now=None) -> float | None:
    """Honor an explicit now or an overridden apps.NOW, else defer to rivia_taint.NOW."""
    if now is not None:
        return float(now)
    if NOW is not time.time:
        return float(NOW())
    return None


def record_taint(source: str | None = None, *, now=None) -> float:
    """Record a process-wide taint time after untrusted outside text is returned."""
    src = source if taint.is_valid_source(source) else taint.DEFAULT_SOURCE
    return taint.mark(src, now=_taint_now(now))


def clear_taint() -> None:
    """Clear the in-memory taint state."""
    taint.clear()


def is_tainted(*, now=None) -> bool:
    """True while within TAINT_TTL_S (10 min) of untrusted outside text."""
    return taint.is_tainted(now=_taint_now(now))


def _now(now=None) -> float:
    return float(NOW()) if now is None else float(now)


def apps_enabled() -> bool:
    """Master env switch: RIVIA_APPS in ('0', 'false', 'off', 'no') disables loading all apps."""
    return os.environ.get("RIVIA_APPS", "1").strip().lower() not in ("0", "false", "off", "no")


def apps_dir() -> str:
    """Where app folders live: $RIVIA_APPS_DIR or <CODE_ROOT>/apps."""
    override = os.environ.get("RIVIA_APPS_DIR")
    if override:
        return os.path.expanduser(override)
    return os.path.join(rivia_paths.CODE_ROOT, "apps")


def _rivia_data_root() -> str:
    return os.path.expanduser(os.environ.get("RIVIA_DIR", "~/rivia"))


def _phone_segments() -> frozenset[str]:
    """Forbidden /phone/v1/ path segments derived directly from rivia_phone_paths (never copied)."""
    import rivia_phone_paths as phone_paths

    segs: set[str] = set()
    for p in phone_paths.PATHS:
        if p.startswith(phone_paths.PREFIX):
            tail = p[len(phone_paths.PREFIX):]
            segs.add(tail.replace("/", "_"))
            for part in tail.split("/"):
                if part and part not in ("turn", "screens", "settings"):
                    segs.add(part)
    return frozenset(segs)


def _rivia_code_module_names() -> frozenset[str]:
    """Every .py module stem in CODE_ROOT and the five server folders (core/doors/body/mind/memory)."""
    names: set[str] = set()
    for folder in rivia_paths.dirs():
        try:
            entries = os.listdir(folder)
        except OSError:
            continue
        for f in entries:
            if f.endswith(".py") and os.path.isfile(os.path.join(folder, f)):
                names.add(f[:-3])
    return frozenset(names)


def validate_manifest(manifest: dict, app_folder: str, *, folder_name: str | None = None) -> dict:
    """Validate an app's manifest.json dict against all app-system rules.

    Raises ValueError with a plain reason on any violation. Returns a normalized copy on success.
    """
    import rivia_registry as registry

    if not isinstance(manifest, dict):
        raise ValueError("manifest must be a JSON object")

    keys = set(manifest.keys())
    missing = sorted(MANIFEST_KEYS - keys)
    if missing:
        raise ValueError("missing manifest key(s): %s" % ", ".join(missing))
    unknown = sorted(keys - (MANIFEST_KEYS | OPTIONAL_MANIFEST_KEYS))
    if unknown:
        raise ValueError("unknown manifest key(s): %s" % ", ".join(unknown))

    name = manifest["name"]
    if not isinstance(name, str) or not APP_NAME_RE.match(name):
        raise ValueError("bad app name %r (must be 2-24 lowercase letters, digits or underscores)" % (name,))

    expected = folder_name if folder_name is not None else os.path.basename(os.path.abspath(app_folder))
    if expected and name != expected:
        raise ValueError("manifest name %r does not match folder name %r" % (name, expected))

    for field in ("label", "version", "description", "switch_title"):
        val = manifest[field]
        if not isinstance(val, str) or not val.strip():
            raise ValueError("manifest %r must be a non-empty string" % field)

    remember = manifest["remember_default"]
    if remember not in REMEMBER_DEFAULTS:
        raise ValueError("remember_default must be one of %s, got %r" % (", ".join(REMEMBER_DEFAULTS), remember))

    scopes = manifest["google_scopes"]
    if not isinstance(scopes, list) or not all(isinstance(s, str) and s.strip() for s in scopes):
        raise ValueError("google_scopes must be a list of non-empty strings")
    norm_app_scopes: list[str] = []
    for s in scopes:
        cs = s.strip()
        if "/auth/drive" in cs.lower():
            raise ValueError("google_scopes must not request Google Drive access (%r)" % (s,))
        if cs not in norm_app_scopes:
            norm_app_scopes.append(cs)
    app_scope_set = set(norm_app_scopes)

    module = manifest["module"]
    if not isinstance(module, str) or not module.strip() or not module.endswith(".py"):
        raise ValueError("module %r must be a .py file inside the app folder" % (module,))
    abs_folder = os.path.abspath(app_folder)
    real_folder = os.path.realpath(abs_folder)
    abs_mod = os.path.abspath(os.path.join(abs_folder, module))
    real_mod = os.path.realpath(abs_mod)
    if (
        not abs_mod.startswith(abs_folder + os.sep)
        or not real_mod.startswith(real_folder + os.sep)
        or os.path.islink(abs_mod)
        or not os.path.isfile(abs_mod)
    ):
        raise ValueError("module %r is not a .py file inside the app folder" % (module,))

    tools_raw = manifest["tools"]
    if not isinstance(tools_raw, list):
        raise ValueError("manifest 'tools' must be a list")

    phone_segs = _phone_segments()
    seen_tools: set[str] = set()
    norm_tools: list[dict] = []
    prefix = name + "_"

    for idx, t in enumerate(tools_raw):
        if not isinstance(t, dict):
            raise ValueError("tool #%d must be a JSON object" % idx)
        tkeys = set(t.keys())
        tmissing = sorted(TOOL_KEYS - tkeys)
        if tmissing:
            raise ValueError("tool #%d missing key(s): %s" % (idx, ", ".join(tmissing)))
        tunknown = sorted(tkeys - (TOOL_KEYS | OPTIONAL_TOOL_KEYS))
        if tunknown:
            raise ValueError("tool #%d has unknown key(s): %s" % (idx, ", ".join(tunknown)))

        tname = t["name"]
        if not isinstance(tname, str) or not tname.strip():
            raise ValueError("tool #%d name must be a non-empty string" % idx)
        if registry._is_forbidden_name(tname):
            raise ValueError("tool name %r is forbidden on Rivia's door" % (tname,))
        if not tname.startswith(prefix) or len(tname) <= len(prefix):
            raise ValueError("tool name %r must start with %r" % (tname, prefix))
        if not TOOL_NAME_RE.match(tname):
            raise ValueError("tool name %r must use lowercase letters, digits and underscores" % (tname,))
        lower = tname.lower()
        if "phone" in lower:
            raise ValueError("tool name %r must not contain 'phone'" % (tname,))
        hit_segs = sorted(seg for seg in phone_segs if seg in lower)
        if hit_segs:
            raise ValueError("tool name %r contains forbidden phone path segment(s): %s" % (tname, ", ".join(hit_segs)))
        if tname in seen_tools:
            raise ValueError("duplicate tool name %r" % (tname,))
        seen_tools.add(tname)

        fn_name = t["fn"]
        if not isinstance(fn_name, str) or not fn_name.isidentifier():
            raise ValueError("tool %r has invalid fn name %r" % (tname, fn_name))

        kind = t["kind"]
        if kind not in registry.KINDS:
            raise ValueError("tool %r has invalid kind %r (expected one of %s)" % (tname, kind, ", ".join(registry.KINDS)))

        sfn_name = t.get("summary_fn")
        if kind == "acts":
            if not isinstance(sfn_name, str) or not sfn_name.isidentifier():
                raise ValueError("acting tool %r must declare a valid 'summary_fn'" % (tname,))
        elif sfn_name is not None:
            if not isinstance(sfn_name, str) or not sfn_name.isidentifier():
                raise ValueError("tool %r has invalid summary_fn %r" % (tname, sfn_name))

        budget = t["time_budget_s"]
        if not isinstance(budget, int) or isinstance(budget, bool) or not (MIN_BUDGET_S <= budget <= MAX_BUDGET_S):
            raise ValueError(
                "tool %r time_budget_s must be an int from %d to %d, got %r"
                % (tname, MIN_BUDGET_S, MAX_BUDGET_S, budget)
            )

        desc = t["description"]
        if not isinstance(desc, str) or not desc.strip():
            raise ValueError("tool %r description must be a non-empty string" % (tname,))

        summary = t["summary"]
        if not isinstance(summary, str):
            raise ValueError("tool %r summary must be a string" % (tname,))

        raw_needs = t.get("needs_scopes")
        norm_needs: list[str] = []
        if raw_needs is not None:
            if not isinstance(raw_needs, list) or not all(isinstance(s, str) and s.strip() for s in raw_needs):
                raise ValueError("tool %r needs_scopes must be a list of non-empty strings" % (tname,))
            for s in raw_needs:
                cs = s.strip()
                if cs not in app_scope_set:
                    raise ValueError(
                        "tool %r needs_scopes %r must be a subset of manifest google_scopes" % (tname, cs)
                    )
                if cs not in norm_needs:
                    norm_needs.append(cs)

        if "untrusted_output" in t:
            raw_untrusted = t["untrusted_output"]
            if not isinstance(raw_untrusted, bool):
                raise ValueError("tool %r untrusted_output must be a bool" % (tname,))
            untrusted_output = raw_untrusted
        else:
            untrusted_output = False

        norm_tools.append({
            "name": tname,
            "fn": fn_name,
            "kind": kind,
            "time_budget_s": budget,
            "description": desc.strip(),
            "summary": summary.strip(),
            "summary_fn": sfn_name,
            "needs_scopes": norm_needs,
            "untrusted_output": untrusted_output,
        })

    norm_depends: list[dict[str, str]] = []
    if "depends" in manifest:
        raw_depends = manifest["depends"]
        if not isinstance(raw_depends, list):
            raise ValueError("manifest 'depends' must be a list")
        if len(raw_depends) > MAX_DEPENDS:
            raise ValueError("manifest 'depends' can have at most %d items" % MAX_DEPENDS)
        seen_deps: set[tuple[str, str]] = set()
        for idx, item in enumerate(raw_depends):
            if not isinstance(item, dict):
                raise ValueError("depends #%d must be a JSON object" % idx)
            dkeys = set(item.keys())
            dunknown = sorted(dkeys - DEPEND_KINDS)
            if dunknown:
                raise ValueError("depends #%d has unknown key(s): %s" % (idx, ", ".join(dunknown)))
            if len(dkeys) != 1:
                raise ValueError("depends #%d must have exactly one of: plugin, tool, skill, routine" % idx)
            dkind = next(iter(dkeys))
            dname = item[dkind]
            if not isinstance(dname, str) or not DEPEND_NAME_RE.match(dname):
                raise ValueError(
                    "depends #%d %s name %r must be 1-64 lowercase letters, digits or underscores"
                    % (idx, dkind, dname)
                )
            pair = (dkind, dname)
            if pair not in seen_deps:
                seen_deps.add(pair)
                norm_depends.append({dkind: dname})

    return {
        "name": name,
        "label": manifest["label"].strip(),
        "version": manifest["version"].strip(),
        "description": manifest["description"].strip(),
        "switch_title": manifest["switch_title"].strip(),
        "module": module,
        "remember_default": remember,
        "google_scopes": norm_app_scopes,
        "tools": norm_tools,
        "depends": norm_depends,
    }


def _own_module_names(app_folder: str) -> set[str]:
    """Module/package names belonging to the app itself inside app_folder."""
    own: set[str] = set()
    try:
        for entry in os.listdir(app_folder):
            if entry in ("__pycache__", "tests") or entry.startswith("."):
                continue
            full = os.path.join(app_folder, entry)
            if entry.endswith(".py") and os.path.isfile(full):
                own.add(entry[:-3])
            elif os.path.isdir(full):
                own.add(entry)
    except OSError:
        pass
    return own


def scan_py_imports(py_path: str, app_folder: str, *, allow_own: set[str] | None = None) -> list[str]:
    """Return disallowed import and tripwire violations for one app module .py file using ast.

    This is a review tripwire for apps that arrive through reviewed PRs, not a security sandbox.
    """
    with open(py_path, encoding="utf-8") as fh:
        source = fh.read()
    tree = ast.parse(source, filename=py_path)

    stdlib = sys.stdlib_module_names
    rivia_mods = _rivia_code_module_names()
    folder_names = set(rivia_paths.FOLDERS)
    own = _own_module_names(app_folder) if allow_own is None else allow_own

    violations: list[str] = []
    sys_aliases: set[str] = {"sys"}
    importlib_aliases: set[str] = {"importlib"}

    def _check(mod_name: str) -> None:
        top = mod_name.split(".")[0]
        if top == "rivia_appkit":
            if mod_name != "rivia_appkit":
                violations.append("disallowed import %r" % mod_name)
            return
        if top in folder_names:
            violations.append("disallowed import from Rivia folder %r" % mod_name)
            return
        if top.startswith("rivia_") or top == "rivia" or top in rivia_mods:
            violations.append("disallowed Rivia module import %r" % mod_name)
            return
        if top in stdlib:
            return
        if top in own:
            return
        violations.append("disallowed non-stdlib import %r" % mod_name)

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                _check(alias.name)
                if alias.name == "sys" and alias.asname:
                    sys_aliases.add(alias.asname)
                if alias.name == "importlib" and alias.asname:
                    importlib_aliases.add(alias.asname)
        elif isinstance(node, ast.ImportFrom):
            if node.level and node.level > 0:
                if node.module:
                    top = node.module.split(".")[0]
                    if top != "rivia_appkit" and (top.startswith("rivia_") or top in rivia_mods or top in folder_names):
                        violations.append("disallowed relative import %r" % node.module)
                continue
            if node.module:
                _check(node.module)
                if node.module == "sys":
                    for alias in node.names:
                        if alias.name == "modules":
                            violations.append("disallowed access to sys.modules")
                if node.module == "importlib":
                    for alias in node.names:
                        if alias.name == "import_module":
                            violations.append("disallowed call/import importlib.import_module")
        elif isinstance(node, ast.Call):
            fn = node.func
            if isinstance(fn, ast.Name):
                if fn.id in _TRIPWIRE_CALLS:
                    violations.append("disallowed call %s()" % fn.id)
                elif fn.id == "import_module":
                    violations.append("disallowed call importlib.import_module()")
            elif isinstance(fn, ast.Attribute):
                if fn.attr in _TRIPWIRE_CALLS:
                    violations.append("disallowed call %s()" % fn.attr)
                elif fn.attr == "import_module" and (
                    not isinstance(fn.value, ast.Name) or fn.value.id in importlib_aliases
                ):
                    violations.append("disallowed call importlib.import_module()")
        elif isinstance(node, ast.Attribute):
            if node.attr == "modules" and isinstance(node.value, ast.Name) and node.value.id in sys_aliases:
                violations.append("disallowed access to sys.modules")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            lower = node.value.lower()
            for lit in _TRIPWIRE_LITERALS:
                if lit in lower:
                    violations.append("disallowed string literal %r" % lit)
    return violations


def check_app_imports(app_folder: str) -> None:
    """AST-check the app's module files under app_folder (skipping __pycache__ and <app>/tests/).
    Raises ValueError on any violation."""
    own = _own_module_names(app_folder)
    abs_root = os.path.abspath(app_folder)
    for root, dirs, files in os.walk(app_folder):
        if os.path.abspath(root) == abs_root:
            dirs[:] = sorted(d for d in dirs if d not in ("__pycache__", "tests"))
        else:
            dirs[:] = sorted(d for d in dirs if d != "__pycache__")
        for f in sorted(files):
            if not f.endswith(".py"):
                continue
            full = os.path.join(root, f)
            bad = scan_py_imports(full, app_folder, allow_own=own)
            if bad:
                rel = os.path.relpath(full, app_folder)
                raise ValueError("%s: %s" % (rel, "; ".join(bad)))


def _cleanup_app(name: str) -> None:
    """Remove any registry tools, layer-10 switch, runners, and loaded sys.modules entry for one app."""
    import rivia_registry as registry
    import rivia_toggles as toggles

    source_tag = "app:%s" % name
    registry.REGISTRY[:] = [e for e in registry.REGISTRY if e.source != source_tag]
    for tname in [k for k, v in list(_TOOL_RUNNERS.items()) if v.get("app") == name]:
        _TOOL_RUNNERS.pop(tname, None)
    toggles.remove_app_switch(name)
    sys.modules.pop("rivia_app_%s" % name, None)


def _cleanup_all_apps() -> None:
    """Remove all previously loaded app tools, switches, runners and modules before a fresh load_all()."""
    import rivia_registry as registry
    import rivia_toggles as toggles

    registry.REGISTRY[:] = [e for e in registry.REGISTRY if not e.source.startswith("app:")]
    _TOOL_RUNNERS.clear()
    app_ids = [p["id"] for p in toggles.P if p["layer"] == 10 and p["id"].startswith("app.")]
    for pid in app_ids:
        toggles.remove_app_switch(pid[len("app."):])
    for mod_name in [m for m in list(sys.modules) if m.startswith("rivia_app_")]:
        sys.modules.pop(mod_name, None)
    _APPS.clear()
    clear_taint()


def _app_data_bytes(name: str) -> int:
    """Total bytes in ~/rivia/apps/<name>/ without ever creating the folder."""
    if not isinstance(name, str) or not APP_NAME_RE.match(name):
        return 0
    folder = os.path.join(_rivia_data_root(), "apps", name)
    if not os.path.isdir(folder) or os.path.islink(folder):
        return 0
    total = 0
    for root, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(root, d))]
        for f in files:
            full = os.path.join(root, f)
            if os.path.islink(full):
                continue
            try:
                total += os.path.getsize(full)
            except OSError:
                pass
    return total


def _short_error(exc: BaseException) -> str:
    msg = str(exc).strip()
    first_line = msg.splitlines()[0][:200] if msg else ""
    if first_line:
        return "%s: %s" % (type(exc).__name__, first_line)
    return type(exc).__name__


def record_loader_failure(exc: BaseException) -> None:
    """Clean up any partial app state and record a top-level loader failure under name '*' for the Hub."""
    try:
        _cleanup_all_apps()
    except Exception:  # noqa: BLE001
        _APPS.clear()
        _TOOL_RUNNERS.clear()
    _APPS[:] = [{
        "name": "*",
        "label": "Apps loader",
        "version": None,
        "description": "",
        "ok": False,
        "error": _short_error(exc),
        "tools": [],
        "tool_defs": [],
        "google_scopes": [],
        "remember_default": "none",
        "depends": [],
    }]


def _validate_tool_fn(tname: str, fn: object) -> inspect.Signature:
    """Apps support plain sync functions without *args or **kwargs."""
    if not callable(fn):
        raise ValueError("tool %r is not callable" % tname)
    if (
        inspect.iscoroutinefunction(fn)
        or inspect.isasyncgenfunction(fn)
        or inspect.iscoroutinefunction(getattr(fn, "__call__", None))
    ):
        raise ValueError("tool %r must be a plain sync function, not async" % tname)
    sig = inspect.signature(fn)
    for param in sig.parameters.values():
        if param.kind == inspect.Parameter.VAR_POSITIONAL:
            raise ValueError("tool %r must not accept *args" % tname)
        if param.kind == inspect.Parameter.VAR_KEYWORD:
            raise ValueError("tool %r must not accept **kwargs" % tname)
    return sig


def _validate_summary_fn(tname: str, sfn_name: str, fn_sig: inspect.Signature, sfn: object) -> inspect.Signature:
    """Verify an acting tool's summary_fn exists, is plain sync, matches fn's signature, and binds cleanly."""
    if not callable(sfn):
        raise ValueError("summary_fn %r for acting tool %r is not callable" % (sfn_name, tname))
    if (
        inspect.iscoroutinefunction(sfn)
        or inspect.isasyncgenfunction(sfn)
        or inspect.iscoroutinefunction(getattr(sfn, "__call__", None))
    ):
        raise ValueError("summary_fn %r for acting tool %r must be a plain sync function" % (sfn_name, tname))
    sfn_sig = inspect.signature(sfn)
    for param in sfn_sig.parameters.values():
        if param.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD):
            raise ValueError("summary_fn %r for acting tool %r must not accept *args or **kwargs" % (sfn_name, tname))

    fn_params = [(p.name, p.kind, p.default is not inspect.Parameter.empty) for p in fn_sig.parameters.values()]
    sfn_params = [(p.name, p.kind, p.default is not inspect.Parameter.empty) for p in sfn_sig.parameters.values()]
    if fn_params != sfn_params:
        raise ValueError("summary_fn %r signature does not match acting tool %r" % (sfn_name, tname))

    # Dry-run binding with all parameters (positional for POSITIONAL_ONLY, keyword for the rest).
    pos_dummy = []
    kw_dummy = {}
    for p in fn_sig.parameters.values():
        if p.kind == inspect.Parameter.POSITIONAL_ONLY:
            pos_dummy.append(None)
        else:
            kw_dummy[p.name] = None
    try:
        sfn_sig.bind(*pos_dummy, **kw_dummy)
    except TypeError as e:
        raise ValueError("summary_fn %r failed signature dry-run for tool %r: %s" % (sfn_name, tname, e)) from e
    return sfn_sig


def _dry_run_fastmcp(resolved: list[tuple[dict, object]]) -> None:
    """Dry-run registration on a throwaway FastMCP instance so any registration error refuses the app here."""
    if not resolved:
        return
    from fastmcp import FastMCP

    dry = FastMCP("rivia-app-dryrun")
    for t, fn in resolved:
        dry.tool(name=t["name"], description=t["description"])(fn)


# ---------- Read-only app metadata lookups ----------

def _app_record(name: str) -> dict | None:
    for rec in _APPS:
        if rec["name"] == name:
            return rec
    return None


def is_loaded(name: str) -> bool:
    rec = _app_record(name)
    return bool(rec and rec["ok"])


def current_app() -> str | None:
    """The app name currently executing inside a tool call or confirmed run, else None."""
    return _CURRENT_APP.get()


def app_label(name: str) -> str:
    rec = _app_record(name)
    if rec and rec.get("label"):
        return rec["label"]
    if isinstance(name, str) and name.strip():
        return name.strip().replace("_", " ").title()
    return "App"


def app_remember_default(name: str) -> str:
    rec = _app_record(name)
    if rec and rec.get("remember_default") in REMEMBER_DEFAULTS:
        return rec["remember_default"]
    return "none"


def declared_google_scopes() -> set[str]:
    """Union of manifest google_scopes across every loaded (ok=True) app."""
    out: set[str] = set()
    for rec in _APPS:
        if rec.get("ok"):
            for s in rec.get("google_scopes") or ():
                if isinstance(s, str) and s.strip():
                    out.add(s.strip())
    return out


def app_google_scopes(name: str) -> list[str] | None:
    """Manifest google_scopes for a loaded app, or None if the app is not loaded."""
    rec = _app_record(name)
    if not rec or not rec.get("ok"):
        return None
    return list(rec.get("google_scopes") or ())


def app_tool_kind(app_name: str, tool_name: str) -> str | None:
    """Return 'reads' or 'acts' for a tool belonging to a loaded app, else None."""
    rec = _app_record(app_name)
    if not rec or not rec.get("ok"):
        return None
    for t in rec.get("tool_defs") or ():
        if t.get("name") == tool_name:
            return t.get("kind")
    return None


def app_depends(name: str) -> list[dict[str, str]]:
    """Declared dependency list for an app (empty list if none or unknown)."""
    rec = _app_record(name)
    if not rec:
        return []
    return [dict(d) for d in (rec.get("depends") or ())]


def depends_status(app_name: str, *, _visiting: frozenset[str] | None = None) -> tuple[bool, list[str]]:
    """Evaluate a plugin's dependency list live in plain code.

    Returns (depends_met: bool, missing: list[str]).
    Never raises and never changes any switch or setting.
    """
    rec = _app_record(app_name)
    if rec is None:
        return True, []
    if not rec.get("ok"):
        err = rec.get("error") or ""
        if isinstance(err, str) and err.startswith("dependency cycle:"):
            return False, [err]
        return False, []
    deps = rec.get("depends") or ()
    if not deps:
        return True, []

    import rivia_registry as registry
    import rivia_routines as routines
    import rivia_skillbook as skillbook
    import rivia_toggles as toggles

    visiting = (_visiting or frozenset()) | {app_name}
    missing: list[str] = []

    for dep in deps:
        if not isinstance(dep, dict) or len(dep) != 1:
            continue
        dkind, dname = next(iter(dep.items()))
        if dkind == "plugin":
            prec = _app_record(dname)
            if prec is None or not prec.get("ok"):
                missing.append("plugin %s (not loaded)" % dname)
            elif "app.%s" % dname not in toggles.BY_ID or not toggles.runs("app.%s" % dname):
                missing.append("plugin %s (off)" % dname)
            elif dname in visiting:
                missing.append("plugin %s (dependency cycle)" % dname)
            else:
                sub_ok, _sub_missing = depends_status(dname, _visiting=visiting)
                if not sub_ok:
                    missing.append("plugin %s (unmet dependencies)" % dname)
        elif dkind == "tool":
            entry = registry.entry_by_name(dname)
            if entry is None:
                missing.append("tool %s (not found)" % dname)
            else:
                owner = entry.source[len("app:"):] if (isinstance(entry.source, str) and entry.source.startswith("app:")) else None
                if not registry._switch_runs(entry):
                    missing.append("tool %s (off)" % dname)
                elif owner is not None and (owner in visiting or not depends_status(owner, _visiting=visiting)[0]):
                    missing.append("tool %s (unavailable)" % dname)
                elif not registry._gate_open(entry):
                    missing.append("tool %s (locked)" % dname)
        elif dkind == "skill":
            sk = skillbook._SKILLS.get(dname)
            if sk is None:
                missing.append("skill %s (not found)" % dname)
            elif not skillbook._is_visible(sk, _visiting=visiting):
                missing.append("skill %s (not visible)" % dname)
        elif dkind == "routine":
            rt = routines._ROUTINES.get(dname)
            if rt is None:
                missing.append("routine %s (not found)" % dname)
            elif not routines._is_enabled(rt, _visiting=visiting):
                missing.append("routine %s (off)" % dname)

    return len(missing) == 0, missing


def depends_met(app_name: str, *, _visiting: frozenset[str] | None = None) -> bool:
    """True when every declared dependency of app_name is currently met."""
    met, _missing = depends_status(app_name, _visiting=_visiting)
    return met


def unmet_reply(app_name: str) -> dict | None:
    """If app_name has unmet dependencies, return the uniform 'needs' refusal dict, else None."""
    met, missing = depends_status(app_name)
    if met:
        return None
    what = ", ".join(missing) if missing else "its dependencies"
    return {
        "ok": False,
        "code": "needs",
        "say": "%s needs %s" % (app_name, what),
    }


def is_untrusted_tool(app_name: str | None, tool_name: str | None = None) -> bool:
    """True when a tool (or app) is declared untrusted_output in loaded manifests (or manifest.json on disk)."""
    if isinstance(tool_name, str) and tool_name in _TOOL_RUNNERS:
        return bool(_TOOL_RUNNERS[tool_name].get("untrusted_output", False))
    if isinstance(app_name, str) and app_name:
        rec = _app_record(app_name)
        if rec and rec.get("ok"):
            defs = rec.get("tool_defs") or []
            if isinstance(tool_name, str) and tool_name:
                for t in defs:
                    if t.get("name") == tool_name:
                        return bool(t.get("untrusted_output", False))
                return False
            return any(bool(t.get("untrusted_output", False)) for t in defs)
        if APP_NAME_RE.match(app_name):
            candidates = [os.path.join(apps_dir(), app_name, "manifest.json")]
            code_manifest = os.path.join(rivia_paths.CODE_ROOT, "apps", app_name, "manifest.json")
            if code_manifest not in candidates:
                candidates.append(code_manifest)
            for mpath in candidates:
                if not os.path.isfile(mpath):
                    continue
                try:
                    with open(mpath, encoding="utf-8") as fh:
                        raw = json.load(fh)
                    tools_raw = raw.get("tools") if isinstance(raw, dict) else None
                    if isinstance(tools_raw, list):
                        if isinstance(tool_name, str) and tool_name:
                            for t in tools_raw:
                                if isinstance(t, dict) and t.get("name") == tool_name:
                                    return bool(t.get("untrusted_output", False))
                            return False
                        return any(isinstance(t, dict) and bool(t.get("untrusted_output", False)) for t in tools_raw)
                except (OSError, ValueError, TypeError):
                    pass
    return False


def _taint_source_for(runner: dict, reply: dict) -> str:
    """Choose the taint source label from a tool reply or its app metadata."""
    raw_src = reply.get("source") if isinstance(reply, dict) else None
    if taint.is_valid_source(raw_src):
        return raw_src
    app_name = runner.get("app")
    if app_name == "gmail":
        return "email"
    if app_name == "calendar":
        return "calendar_invite"
    if taint.is_valid_source(app_name):
        return app_name
    return taint.DEFAULT_SOURCE


def is_tool_unlocked(app_name: str, tool_name: str) -> bool:
    """True when an acting tool is unlocked in apps_settings.json. Fail-closed."""
    import rivia_apps_settings as apps_settings

    return apps_settings.is_unlocked(app_name, tool_name)


def _tool_mode(tool_name: str) -> int:
    """Read-only lookup of stored skill mode for 'tool:<name>' in rivia_skills (default 1)."""
    try:
        import rivia_skills as skills
        sid = "tool:%s" % tool_name
        if skills.hard(sid):
            return 1
        m = skills.read_modes().get(sid, 1)
        return int(m) if isinstance(m, int) and m in (1, 2, 3) else 1
    except Exception:  # noqa: BLE001
        return 1


# ---------- Day-log writing helper (A) ----------

def _effective_remember(app_name: str, default: str | None = None) -> str:
    import rivia_apps_settings as apps_settings

    fb = default if default in REMEMBER_DEFAULTS else app_remember_default(app_name)
    return apps_settings.get_remember(app_name, default=fb)


def _format_log_text(remember: str, note: str | None, details: str | None) -> str:
    if remember == "none":
        return ""
    n = note.strip() if isinstance(note, str) else ""
    d = details.strip() if isinstance(details, str) else ""
    if remember == "note":
        return n
    if remember == "details":
        if n and d:
            return "%s %s" % (n, d)
        return n or d
    return ""


def _in_practice_mode() -> bool:
    """True when Gate 5 practice_mode is active in the current execution context."""
    try:
        import rivia_routines as routines
        return routines.in_practice_mode()
    except Exception:  # noqa: BLE001
        return False


def _write_tool_log(
    app_name: str,
    tool_name: str,
    note: str | None,
    details: str | None = None,
    *,
    app_label_str: str | None = None,
    remember_default: str | None = None,
    extra_meta: dict | None = None,
    now=None,
) -> int:
    """Write a kind='tool' row to today.db via rivia_memory.log_tool under l9 and the app's remember setting."""
    if _in_practice_mode():
        return 0
    try:
        remember = _effective_remember(app_name, default=remember_default)
        text = _format_log_text(remember, note, details)
        if not text:
            return 0
        import rivia_memory as memory

        meta = {
            "app": app_name,
            "tool": tool_name,
            "remember": remember,
            "label": app_label_str or app_label(app_name),
        }
        if isinstance(extra_meta, dict):
            for k, v in extra_meta.items():
                if k not in ("app", "tool", "remember"):
                    meta[k] = v
        return memory.log_tool(app_name, tool_name, text, meta=meta, now=_now(now))
    except Exception:  # noqa: BLE001
        return 0


# ---------- Pending actions in core.db (B) ----------

def _core_has_pending_table() -> bool:
    path = store.db_path("core")
    if not os.path.exists(path):
        return False
    try:
        con = sqlite3.connect("file:%s?mode=ro" % path, uri=True, timeout=5)
        try:
            row = con.execute("select 1 from sqlite_master where type='table' and name='app_pending'").fetchone()
            return row is not None
        finally:
            con.close()
    except sqlite3.Error:
        return False


def _pending_open() -> sqlite3.Connection:
    con = store.connect("core", PENDING_SCHEMA)
    cols = {r[1] for r in con.execute("pragma table_info(app_pending)").fetchall()}
    if "reported_at" not in cols:
        con.execute("alter table app_pending add column reported_at real")
    if "started_at" not in cols:
        con.execute("alter table app_pending add column started_at real")
    if "origin" not in cols:
        con.execute("alter table app_pending add column origin text default 'chat'")
    return con


def _compact_result(state: str, result_obj: object) -> dict:
    """Keep only {'ok': bool, 'code': str|None} in app_pending.result_json (never the full tool reply)."""
    if isinstance(result_obj, dict):
        st = result_obj.get("status")
        if st in ("needs_google_permission", "needs_confirm"):
            return {"ok": False, "code": str(st)}
        ok_flag = bool(result_obj.get("ok")) if "ok" in result_obj else (state == "confirmed")
        if ok_flag:
            return {"ok": True, "code": None}
        err = result_obj.get("error")
        code = (
            (err.get("code") if isinstance(err, dict) else None)
            or (result_obj.get("code") if isinstance(result_obj.get("code"), str) and result_obj.get("code") else None)
            or "tool_error"
        )
        return {"ok": False, "code": str(code)}
    return {"ok": state == "confirmed", "code": None if state == "confirmed" else "tool_error"}


def _prune_pending(con: sqlite3.Connection, now: float) -> None:
    """Prune only decided rows by the 7-day / 200-row cap; never delete open ('pending') or 'running' rows."""
    cutoff = now - PENDING_KEEP_DAYS * 86400
    con.execute(
        "delete from app_pending where state in %s and created_at < ?" % _DECIDED_STATES_SQL,
        (cutoff,),
    )
    con.execute(
        "delete from app_pending where state in %s and rowid not in "
        "(select rowid from app_pending where state in %s order by created_at desc, rowid desc limit ?)"
        % (_DECIDED_STATES_SQL, _DECIDED_STATES_SQL),
        (PENDING_MAX_ROWS,),
    )


def _fail_stuck_running_locked(con: sqlite3.Connection, now: float) -> int:
    """Mark any row still 'running' after RUNNING_STUCK_S (120 s) as failed (interrupted) with args wiped."""
    interrupted_json = json.dumps({"ok": False, "code": "interrupted"}, sort_keys=True)
    cur = con.execute(
        "update app_pending set state = 'failed', args_json = '{}', result_json = ?, decided_at = ? "
        "where state = 'running' and coalesce(started_at, created_at) <= ?",
        (interrupted_json, now, now - RUNNING_STUCK_S),
    )
    return int(cur.rowcount or 0)


def _recover_stuck_pending(*, now=None) -> int:
    """Sweep any stuck 'running' rows once at load without creating core.db if absent."""
    if not _core_has_pending_table():
        return 0
    ts = _now(now)
    con = _pending_open()
    try:
        con.execute("begin immediate")
        try:
            n = _fail_stuck_running_locked(con, ts)
            if n:
                _prune_pending(con, ts)
            con.execute("commit")
            return n
        except Exception:
            con.execute("rollback")
            raise
    finally:
        con.close()


def _expire_pending_locked(con: sqlite3.Connection, now: float) -> list[tuple[str, str, str]]:
    """Mark overdue pending rows expired inside an active transaction (wiping args_json). Returns [(app, tool, summary), ...]."""
    rows = con.execute(
        "select id, app, tool, summary from app_pending where state = 'pending' and expires_at <= ?",
        (now,),
    ).fetchall()
    if not rows:
        return []
    expired_json = json.dumps({"ok": False, "code": "expired"}, sort_keys=True)
    con.executemany(
        "update app_pending set state = 'expired', args_json = '{}', result_json = ?, decided_at = ? "
        "where id = ? and state = 'pending'",
        [(expired_json, now, r[0]) for r in rows],
    )
    return [(r[1], r[2], r[3]) for r in rows]


def _log_expired_rows(expired: list[tuple[str, str, str]], now: float) -> None:
    for app_name, tool_name, summary in expired:
        _write_tool_log(
            app_name,
            tool_name,
            "%s (it expired)" % summary,
            None,
            extra_meta={"state": "expired"},
            now=now,
        )


def create_pending(app_name: str, tool_name: str, args_dict: dict, summary: str, *, now=None) -> str:
    """Create a pending action row in core.db app_pending and return its 16-hex id."""
    import rivia_rules as rules
    ts = _now(now)
    pid = secrets.token_hex(8)
    args_json = json.dumps(args_dict, sort_keys=True)
    con = _pending_open()
    try:
        con.execute("begin immediate")
        try:
            con.execute(
                "insert into app_pending(id, app, tool, args_json, summary, created_at, expires_at, state, "
                "result_json, decided_at, reported_at, started_at, origin) values (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (pid, app_name, tool_name, args_json, summary, ts, ts + PENDING_TTL_S, "pending",
                 None, None, None, None, rules.current_origin()),
            )
            _prune_pending(con, ts)
            con.execute("commit")
        except Exception:
            con.execute("rollback")
            raise
    finally:
        con.close()
    return pid


def list_pending(*, now=None) -> list[dict]:
    """Open pending actions [{id, app, label, tool, summary, created_at, expires_at}].
    Marks overdue actions expired and stuck running actions failed on read."""
    if not _core_has_pending_table():
        return []
    ts = _now(now)
    expired: list[tuple[str, str, str]] = []
    con = _pending_open()
    try:
        con.execute("begin immediate")
        try:
            n_stuck = _fail_stuck_running_locked(con, ts)
            expired = _expire_pending_locked(con, ts)
            if n_stuck or expired:
                _prune_pending(con, ts)
            rows = con.execute(
                "select id, app, tool, summary, created_at, expires_at "
                "from app_pending where state = 'pending' order by created_at asc, rowid asc"
            ).fetchall()
            con.execute("commit")
        except Exception:
            con.execute("rollback")
            raise
    finally:
        con.close()
    if expired:
        _log_expired_rows(expired, ts)
    return [
        {
            "id": r[0],
            "app": r[1],
            "label": app_label(r[1]),
            "tool": r[2],
            "summary": r[3],
            "created_at": r[4],
            "expires_at": r[5],
        }
        for r in rows
    ]


def pending_count(*, now=None) -> int:
    """Number of currently open pending actions (without creating core.db if absent)."""
    return len(list_pending(now=now))


def consume_decided_actions(*, record: bool = True, now=None) -> list[dict]:
    """Actions decided since the last turn/context call that hasn't reported them yet: [{summary, state}].
    Marks them reported only when record=True. Never creates core.db when no pending table exists."""
    if not _core_has_pending_table():
        return []
    ts = _now(now)
    if not record:
        con = _pending_open()
        try:
            rows = con.execute(
                "select summary, state from app_pending "
                "where state in %s and decided_at is not null and reported_at is null "
                "order by decided_at asc, rowid asc" % _DECIDED_STATES_SQL
            ).fetchall()
        finally:
            con.close()
        return [{"summary": r[0], "state": r[1]} for r in rows]

    expired: list[tuple[str, str, str]] = []
    con = _pending_open()
    try:
        con.execute("begin immediate")
        try:
            n_stuck = _fail_stuck_running_locked(con, ts)
            expired = _expire_pending_locked(con, ts)
            if n_stuck or expired:
                _prune_pending(con, ts)
            rows = con.execute(
                "select id, summary, state from app_pending "
                "where state in %s and decided_at is not null and reported_at is null "
                "order by decided_at asc, rowid asc" % _DECIDED_STATES_SQL
            ).fetchall()
            if rows:
                con.executemany(
                    "update app_pending set reported_at = ? where id = ? and reported_at is null",
                    [(ts, r[0]) for r in rows],
                )
            con.execute("commit")
        except Exception:
            con.execute("rollback")
            raise
    finally:
        con.close()
    if expired:
        _log_expired_rows(expired, ts)
    return [{"summary": r[1], "state": r[2]} for r in rows]


# ---------- The single wrapper path for every app tool ----------

def _missing_scopes_reply(app_name: str, needs_scopes) -> dict | None:
    """If any per-tool needs_scopes are not granted, return the ok=True needs_google_permission reply."""
    if not needs_scopes:
        return None
    import rivia_google as google

    miss = google.missing_scopes(*needs_scopes)
    if miss:
        return {
            "ok": True,
            "status": "needs_google_permission",
            "app": app_name,
            "scopes": miss,
            "say": GOOGLE_PERM_SAY,
        }
    return None


def _run_tool_body(runner: dict, args: tuple, kwargs: dict, *, fallback_note: str | None = None, now=None):
    """Run the underlying app tool fn, convert needs_google_permission replies, pop 'log' and write the day-log row.

    Returns (clean_reply, logged_note_or_None).
    """
    app_name = runner["app"]
    app_lbl = runner["label"]
    tool_name = runner["tool"]
    remember_default = runner["remember_default"]
    fn = runner["fn"]

    miss_reply = _missing_scopes_reply(app_name, runner.get("needs_scopes"))
    if miss_reply is not None:
        return miss_reply, None

    cv_tok = _CURRENT_APP.set(app_name)
    try:
        result = fn(*args, **kwargs)
    finally:
        _CURRENT_APP.reset(cv_tok)
    if not isinstance(result, dict):
        if fallback_note:
            _write_tool_log(
                app_name,
                tool_name,
                fallback_note,
                None,
                app_label_str=app_lbl,
                remember_default=remember_default,
                now=now,
            )
        return result, fallback_note

    if result.get("ok") is False and result.get("code") == "needs_google_permission":
        scopes = result.get("scopes")
        return {
            "ok": True,
            "status": "needs_google_permission",
            "app": app_name,
            "scopes": list(scopes) if isinstance(scopes, (list, tuple)) else [],
            "say": GOOGLE_PERM_SAY,
        }, None

    out = dict(result)
    is_untrusted = bool(runner.get("untrusted_output")) or (out.get("untrusted") is True)
    starts_taint = (
        is_untrusted
        and out.get("ok") is True
        and out.get("status") not in ("needs_confirm", "needs_google_permission")
    )
    taint_source = _taint_source_for(runner, out) if starts_taint else None
    log_extra = {"untrusted": True, "source": taint_source} if starts_taint else None

    logged_note = None
    if "log" in out:
        log_obj = out.pop("log")
        if isinstance(log_obj, dict):
            note = log_obj.get("note")
            details = log_obj.get("details")
            if isinstance(note, str) and note.strip():
                logged_note = note.strip()
            _write_tool_log(
                app_name,
                tool_name,
                note,
                details,
                app_label_str=app_lbl,
                remember_default=remember_default,
                extra_meta=log_extra,
                now=now,
            )
    elif fallback_note and out.get("ok") is not False:
        logged_note = fallback_note
        _write_tool_log(
            app_name,
            tool_name,
            fallback_note,
            None,
            app_label_str=app_lbl,
            remember_default=remember_default,
            extra_meta=log_extra,
            now=now,
        )

    if starts_taint and not _in_practice_mode():
        record_taint(taint_source, now=now)

    return out, logged_note


def _make_tool_wrapper(runner: dict):
    """Build the single loader-made sync wrapper around an app tool fn (preserving FastMCP's schema)."""
    fn = runner["fn"]
    fn_sig = runner["fn_sig"]
    kind = runner["kind"]
    app_name = runner["app"]
    tool_name = runner["tool"]
    fallback_summary = runner["summary"]

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        live = _TOOL_RUNNERS.get(tool_name) or runner
        in_practice = _in_practice_mode()
        if not in_practice:
            unmet = unmet_reply(app_name)
            if unmet is not None:
                return unmet
        if kind == "acts" and not in_practice and not is_tool_unlocked(app_name, tool_name):
            return {"ok": False, "code": "locked"}
        try:
            bound_for_rules = live["fn_sig"].bind(*args, **kwargs)
            bound_for_rules.apply_defaults()
            rule_args = dict(bound_for_rules.arguments)
        except TypeError:
            rule_args = dict(kwargs)
        needs_confirm_rule = False
        try:
            import rivia_rules as rules
            ev = rules.evaluate(
                [{"tool": tool_name, "args": rule_args}],
                origin=rules.current_origin(),
                count=(not in_practice),
            )
            if not isinstance(ev, dict) or "allowed" not in ev:
                raise RuntimeError("invalid rules checker reply")
            if not ev.get("allowed"):
                blocked = ev.get("blocked") or []
                first = blocked[0] if blocked and isinstance(blocked[0], dict) else {}
                rule_text = str(first.get("rule") or first.get("why") or "blocked by a rule").strip()
                return {
                    "ok": False,
                    "code": "rule_blocked",
                    "say": "Jordan's rule: %s" % rule_text,
                }
            needs_confirm_rule = rules.current_origin() == "goal" or bool(ev.get("needs_confirm"))
        except Exception as e:  # noqa: BLE001
            print("rivia rules: check failed for %s (%s)" % (tool_name, type(e).__name__), file=sys.stderr)
            if kind == "acts":
                return {
                    "ok": False,
                    "code": "rule_blocked",
                    "say": "rules could not be checked",
                }
        if kind == "acts" and in_practice:
            would_do = ""
            try:
                bound = live["fn_sig"].bind(*args, **kwargs)
                bound.apply_defaults()
                summary_fn = live["summary_fn"]
                cv_tok = _CURRENT_APP.set(app_name)
                try:
                    would_do = str(summary_fn(*bound.args, **bound.kwargs) or "").strip()
                finally:
                    _CURRENT_APP.reset(cv_tok)
            except Exception:  # noqa: BLE001
                would_do = ""
            if not would_do:
                try:
                    args_str = json.dumps(rule_args, sort_keys=True, ensure_ascii=False)
                except (TypeError, ValueError):
                    args_str = str(rule_args)
                would_do = "%s %s" % (tool_name, args_str)
            reply = {
                "ok": True,
                "practice": True,
                "would_do": would_do,
            }
            if not is_tool_unlocked(app_name, tool_name):
                # Locked in real use: say so, so the practice log shows it would be refused for real.
                reply["locked"] = True
            return reply
        miss_reply = _missing_scopes_reply(app_name, live.get("needs_scopes"))
        if miss_reply is not None:
            return miss_reply
        tainted = is_tainted() if kind == "acts" else False
        if kind == "acts" and (tainted or agent_pause.is_paused() or needs_confirm_rule
                               or _tool_mode(tool_name) == 1):
            bound = live["fn_sig"].bind(*args, **kwargs)
            bound.apply_defaults()
            summary_fn = live["summary_fn"]
            cv_tok = _CURRENT_APP.set(app_name)
            try:
                summary_text = str(summary_fn(*bound.args, **bound.kwargs) or "").strip()
            except Exception:  # noqa: BLE001
                return {"ok": False, "code": "summary_failed",
                        "error": {"code": "summary_failed", "msg": "Could not build confirmation summary."}}
            finally:
                _CURRENT_APP.reset(cv_tok)
            if not summary_text:
                summary_text = live.get("summary") or fallback_summary or tool_name
            if tainted and not summary_text.startswith(TAINT_SUMMARY_PREFIX):
                summary_text = TAINT_SUMMARY_PREFIX + summary_text
            try:
                args_dict = dict(bound.arguments)
                pid = create_pending(app_name, tool_name, args_dict, summary_text)
            except Exception:  # noqa: BLE001
                return {"ok": False, "code": "pending_failed",
                        "error": {"code": "pending_failed", "msg": "Could not queue confirmation."}}
            return {
                "ok": True,
                "status": "needs_confirm",
                "confirm_id": pid,
                "summary": summary_text,
                "say": CONFIRM_SAY,
            }
        reply, _note = _run_tool_body(live, args, kwargs)
        return reply

    return wrapper


def decide_pending(pending_id: str, decision: str, *, door: str, now=None) -> tuple[int, dict]:
    """Complete a pending acting tool by phone tap (door='app_button' only). Returns (http_status, body)."""
    import rivia_toggles as toggles
    import rivia_tools as tools

    if door != CONFIRM_DOOR:
        return 403, {"ok": False, "code": "not_allowed", "error": "only your app's button can confirm actions"}
    if not isinstance(pending_id, str) or not pending_id.strip() or len(pending_id) > 64:
        return 400, {"ok": False, "code": "bad_request", "error": "send id and decision (confirm or decline)"}
    if decision not in ("confirm", "decline"):
        return 400, {"ok": False, "code": "bad_request", "error": "decision must be confirm or decline"}

    pid = pending_id.strip()
    ts = _now(now)
    con = _pending_open()
    try:
        con.execute("begin immediate")
        try:
            n_stuck = _fail_stuck_running_locked(con, ts)
            row = con.execute(
                "select app, tool, args_json, summary, expires_at, state, origin from app_pending where id = ?",
                (pid,),
            ).fetchone()
            if row is None:
                if n_stuck:
                    _prune_pending(con, ts)
                    con.execute("commit")
                else:
                    con.execute("rollback")
                return 404, {"ok": False, "code": "not_found", "error": "no such pending action"}
            app_name, tool_name, args_json, summary, expires_at, state, origin = row
            if state == "expired":
                if n_stuck:
                    _prune_pending(con, ts)
                    con.execute("commit")
                else:
                    con.execute("rollback")
                return 409, {"ok": False, "code": "expired", "error": "action has expired"}
            if state != "pending":
                if n_stuck:
                    _prune_pending(con, ts)
                    con.execute("commit")
                else:
                    con.execute("rollback")
                return 409, {"ok": False, "code": "already_decided", "error": "action already %s" % state}
            if expires_at <= ts:
                expired_json = json.dumps({"ok": False, "code": "expired"}, sort_keys=True)
                con.execute(
                    "update app_pending set state = 'expired', args_json = '{}', result_json = ?, decided_at = ? "
                    "where id = ? and state = 'pending'",
                    (expired_json, ts, pid),
                )
                _prune_pending(con, ts)
                con.execute("commit")
                expired_now = True
            elif decision == "decline":
                declined_json = json.dumps({"ok": False, "code": "declined"}, sort_keys=True)
                con.execute(
                    "update app_pending set state = 'declined', args_json = '{}', result_json = ?, decided_at = ? "
                    "where id = ? and state = 'pending'",
                    (declined_json, ts, pid),
                )
                _prune_pending(con, ts)
                con.execute("commit")
                expired_now = False
            else:
                # Claim the row atomically before running the tool outside the write lock.
                claimed = con.execute(
                    "update app_pending set state = 'running', started_at = ? where id = ? and state = 'pending'",
                    (ts, pid),
                ).rowcount
                if n_stuck:
                    _prune_pending(con, ts)
                con.execute("commit")
                if claimed != 1:
                    return 409, {"ok": False, "code": "already_decided", "error": "action already in progress"}
                expired_now = False
        except Exception:
            con.execute("rollback")
            raise
    finally:
        con.close()

    if expired_now:
        _write_tool_log(app_name, tool_name, "%s (it expired)" % summary, None,
                        extra_meta={"state": "expired"}, now=ts)
        return 409, {"ok": False, "code": "expired", "error": "action has expired"}

    if decision == "decline":
        _write_tool_log(app_name, tool_name, "%s (he declined)" % summary, None,
                        extra_meta={"state": "declined"}, now=ts)
        return 200, {"ok": True, "state": "declined", "result_summary": "Declined: %s" % summary}

    # Confirm path: verify app & tool are loaded and switched on, then run through the wrapper path minus mode check.
    finalized = False
    try:
        runner = _TOOL_RUNNERS.get(tool_name)
        if runner is None or runner.get("app") != app_name or not toggles.runs("app.%s" % app_name):
            fail_res = {"ok": False, "code": "switched_off"}
            _finalize_pending(pid, "failed", fail_res, ts)
            finalized = True
            return 409, {"ok": False, "code": "switched_off", "error": "app is switched off or not loaded"}
        unmet = unmet_reply(app_name)
        if unmet is not None:
            _finalize_pending(pid, "failed", {"ok": False, "code": "needs"}, ts)
            finalized = True
            return 409, {"ok": False, "code": "needs", "error": unmet["say"]}
        if runner.get("kind") == "acts" and not is_tool_unlocked(app_name, tool_name):
            _finalize_pending(pid, "expired", {"ok": False, "code": "locked"}, ts)
            finalized = True
            return 409, {"ok": False, "code": "locked", "error": "tool is locked until a level-up"}

        try:
            stored_args = json.loads(args_json or "{}")
            if not isinstance(stored_args, dict):
                stored_args = {}
        except ValueError:
            fail_res = {"ok": False, "code": "bad_args"}
            _finalize_pending(pid, "failed", fail_res, ts)
            finalized = True
            return 200, {"ok": True, "state": "failed", "result_summary": "Failed (bad_args)"}

        if origin == "goal":
            import rivia_jobs
            if not rivia_jobs.may_confirm(pid, tool_name, stored_args, ts):
                _finalize_pending(pid, "failed", {"ok": False, "code": "goal_blocked"}, ts)
                finalized = True
                return 409, {"ok": False, "code": "goal_blocked", "error": "Goal no longer allowed."}

        holder = {"note": None}

        def _exec_confirmed():
            bound = runner["fn_sig"].bind(**stored_args)
            reply, note = _run_tool_body(runner, bound.args, bound.kwargs, fallback_note=summary, now=ts)
            holder["note"] = note
            return reply

        logged_exec = tools.log_fixed(_exec_confirmed, door="app", name=tool_name, confirmed=True)
        try:
            import rivia_rules as rules
            with rules.origin_context(origin):
                res = logged_exec()
        except Exception as e:  # noqa: BLE001
            fail_res = {"ok": False, "code": "internal"}
            _finalize_pending(pid, "failed", fail_res, ts)
            finalized = True
            return 200, {"ok": True, "state": "failed", "result_summary": "Failed (%s)" % type(e).__name__}

        extra_reply = {}
        if isinstance(res, dict) and res.get("status") == "needs_google_permission":
            final_state = "failed"
            result_summary = "Needs Google permission."
            scopes = res.get("scopes")
            extra_reply = {
                "status": "needs_google_permission",
                "scopes": list(scopes) if isinstance(scopes, (list, tuple)) else [],
            }
        elif isinstance(res, dict) and res.get("ok") is False:
            final_state = "failed"
            err = res.get("error")
            code = (
                (err.get("code") if isinstance(err, dict) else None)
                or (res.get("code") if isinstance(res.get("code"), str) and res.get("code") else None)
                or "tool_error"
            )
            result_summary = "Failed (%s)" % code
        else:
            final_state = "confirmed"
            result_summary = holder["note"] or summary

        _finalize_pending(pid, final_state, res, ts)
        finalized = True
        out_reply = {"ok": True, "state": final_state, "result_summary": result_summary}
        out_reply.update(extra_reply)
        return 200, out_reply
    finally:
        if not finalized:
            _finalize_pending(pid, "failed", {"ok": False, "code": "aborted"}, ts)


def _finalize_pending(pid: str, state: str, result_obj: object, ts: float) -> None:
    """Record a terminal state with args_json wiped to '{}' and compact result_json ({ok, code})."""
    res_json = json.dumps(_compact_result(state, result_obj), sort_keys=True)
    con = _pending_open()
    try:
        con.execute("begin immediate")
        try:
            con.execute(
                "update app_pending set state = ?, args_json = '{}', result_json = ?, decided_at = ? where id = ?",
                (state, res_json, ts, pid),
            )
            _prune_pending(con, ts)
            con.execute("commit")
        except Exception:
            con.execute("rollback")
            raise
    finally:
        con.close()


# ---------- Loader ----------

def _load_one(folder_name: str, folder: str) -> dict:
    import rivia_registry as registry
    import rivia_toggles as toggles

    label = folder_name
    version = None
    description = ""
    app_name = folder_name
    try:
        manifest_path = os.path.join(folder, "manifest.json")
        with open(manifest_path, encoding="utf-8") as fh:
            raw = json.load(fh)
        if isinstance(raw, dict):
            if isinstance(raw.get("label"), str) and raw["label"].strip():
                label = raw["label"].strip()
            if isinstance(raw.get("version"), str) and raw["version"].strip():
                version = raw["version"].strip()
            if isinstance(raw.get("description"), str) and raw["description"].strip():
                description = raw["description"].strip()

        manifest = validate_manifest(raw, folder, folder_name=folder_name)
        app_name = manifest["name"]
        label = manifest["label"]
        version = manifest["version"]
        description = manifest["description"]

        # AST import and tripwire check BEFORE executing any module code.
        check_app_imports(folder)

        mod_path = os.path.join(folder, manifest["module"])
        mod_name = "rivia_app_%s" % app_name
        spec = importlib.util.spec_from_file_location(mod_name, mod_path)
        if spec is None or spec.loader is None:
            raise ImportError("could not build module spec for %r" % manifest["module"])
        mod = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = mod
        spec.loader.exec_module(mod)

        # Resolve, signature-check, wrap, and dry-run every declared tool before registering anything.
        existing_names = {e.name for e in registry.REGISTRY}
        resolved: list[tuple[dict, object, dict]] = []
        for t in manifest["tools"]:
            if t["name"] in existing_names:
                raise ValueError("tool name %r collides with an existing tool" % t["name"])
            fn = getattr(mod, t["fn"], None)
            if not callable(fn):
                raise ValueError("module %r has no callable %r" % (manifest["module"], t["fn"]))
            fn_sig = _validate_tool_fn(t["name"], fn)
            sfn = None
            if t["kind"] == "acts":
                sfn_name = t["summary_fn"]
                sfn = getattr(mod, sfn_name, None)
                if not callable(sfn):
                    raise ValueError("module %r has no callable summary_fn %r" % (manifest["module"], sfn_name))
                _validate_summary_fn(t["name"], sfn_name, fn_sig, sfn)
            runner = {
                "app": app_name,
                "label": label,
                "tool": t["name"],
                "kind": t["kind"],
                "summary": t["summary"],
                "remember_default": manifest["remember_default"],
                "fn": fn,
                "fn_sig": fn_sig,
                "summary_fn": sfn,
                "needs_scopes": list(t.get("needs_scopes") or ()),
                "untrusted_output": bool(t.get("untrusted_output", False)),
            }
            wrapped = _make_tool_wrapper(runner)
            resolved.append((t, wrapped, runner))

        _dry_run_fastmcp([(t, wrapped) for t, wrapped, _r in resolved])

        toggles.add_app_switch(app_name, manifest["switch_title"])
        switch_id = "app.%s" % app_name
        source_tag = "app:%s" % app_name
        tool_names: list[str] = []
        for t, wrapped, runner in resolved:
            gate = functools.partial(is_tool_unlocked, app_name, t["name"]) if t["kind"] == "acts" else None
            registry.register(registry.ToolEntry(
                name=t["name"],
                description=t["description"],
                label=label,
                switch=switch_id,
                kind=t["kind"],
                time_budget_s=t["time_budget_s"],
                fn=wrapped,
                summary=t["summary"],
                source=source_tag,
                gate=gate,
            ))
            _TOOL_RUNNERS[t["name"]] = runner
            tool_names.append(t["name"])

        return {
            "name": app_name,
            "label": label,
            "version": version,
            "description": description,
            "ok": True,
            "error": None,
            "tools": tool_names,
            "tool_defs": list(manifest["tools"]),
            "google_scopes": list(manifest["google_scopes"]),
            "remember_default": manifest["remember_default"],
            "depends": list(manifest["depends"]),
        }
    except (Exception, SystemExit) as e:  # noqa: BLE001
        _cleanup_app(app_name)
        if folder_name != app_name:
            _cleanup_app(folder_name)
        print(
            "rivia: app %s did not load (%s); everything else keeps running." % (folder_name, type(e).__name__),
            file=sys.stderr,
        )
        return {
            "name": folder_name,
            "label": label,
            "version": version,
            "description": description,
            "ok": False,
            "error": _short_error(e),
            "tools": [],
            "tool_defs": [],
            "google_scopes": [],
            "remember_default": "none",
            "depends": [],
        }


def _skill_and_routine_owners(valid_plugins: set[str]) -> tuple[dict[str, str], dict[str, str]]:
    """Read-only lookup of skill -> plugin and routine -> plugin ownership on disk for cycle detection."""
    skill_owners: dict[str, str] = {}
    routine_owners: dict[str, str] = {}
    try:
        import rivia_skillbook as skillbook
        sroot = skillbook.skills_dir()
        if os.path.isdir(sroot):
            for entry in sorted(os.listdir(sroot)):
                if entry.startswith(".") or entry == "__pycache__":
                    continue
                jpath = os.path.join(sroot, entry, "skill.json")
                if not os.path.isfile(jpath) or os.path.islink(jpath):
                    continue
                try:
                    with open(jpath, encoding="utf-8") as fh:
                        raw = json.load(fh)
                except (OSError, ValueError):
                    continue
                if isinstance(raw, dict):
                    plug = raw.get("plugin")
                    sname = raw.get("name") or entry
                    if isinstance(sname, str) and isinstance(plug, str) and plug in valid_plugins:
                        skill_owners[sname] = plug
    except Exception:  # noqa: BLE001
        pass

    try:
        import rivia_routines as routines
        rroot = routines.routines_dir()
        if os.path.isdir(rroot):
            for entry in sorted(os.listdir(rroot)):
                if entry.startswith(".") or entry == "__pycache__":
                    continue
                jpath = os.path.join(rroot, entry, "routine.json")
                if not os.path.isfile(jpath) or os.path.islink(jpath):
                    continue
                try:
                    with open(jpath, encoding="utf-8") as fh:
                        raw = json.load(fh)
                except (OSError, ValueError):
                    continue
                if isinstance(raw, dict):
                    rname = raw.get("name") or entry
                    plug = raw.get("plugin")
                    if isinstance(rname, str):
                        if isinstance(plug, str) and plug in valid_plugins:
                            routine_owners[rname] = plug
                        else:
                            runs = raw.get("runs")
                            if isinstance(runs, dict) and runs.get("type") == "skill":
                                sname = runs.get("skill")
                                if isinstance(sname, str) and sname in skill_owners:
                                    routine_owners[rname] = skill_owners[sname]
    except Exception:  # noqa: BLE001
        pass

    return skill_owners, routine_owners


def _find_cycle_from(start: str, graph: dict[str, list[str]]) -> list[str] | None:
    """Return a directed cycle path [start, ..., start] if start lies on a dependency cycle, else None."""
    visited: set[str] = set()

    def _dfs(node: str, path: list[str]) -> list[str] | None:
        for nxt in graph.get(node, ()):
            if nxt == start:
                return path + [start]
            if nxt not in visited:
                visited.add(nxt)
                res = _dfs(nxt, path + [nxt])
                if res is not None:
                    return res
        return None

    return _dfs(start, [start])


def _detect_dependency_cycles(candidates: list[tuple[str, str]]) -> dict[str, dict]:
    """Pre-validate manifests to detect dependency cycles before executing any app code.
    Returns {folder_name: failed_record} for every plugin involved in a cycle."""
    valid: dict[str, dict] = {}
    tool_owners: dict[str, str] = {}
    for folder_name, folder in candidates:
        mpath = os.path.join(folder, "manifest.json")
        try:
            with open(mpath, encoding="utf-8") as fh:
                raw = json.load(fh)
            manifest = validate_manifest(raw, folder, folder_name=folder_name)
        except Exception:  # noqa: BLE001
            continue
        pname = manifest["name"]
        valid[pname] = manifest
        for t in manifest["tools"]:
            tool_owners[t["name"]] = pname

    if not valid:
        return {}

    valid_set = set(valid)
    skill_owners, routine_owners = _skill_and_routine_owners(valid_set)

    graph: dict[str, list[str]] = {}
    for pname, manifest in valid.items():
        edges: list[str] = []
        for dep in manifest["depends"]:
            dkind, dname = next(iter(dep.items()))
            target = None
            if dkind == "plugin":
                target = dname
            elif dkind == "tool":
                target = tool_owners.get(dname)
            elif dkind == "skill":
                target = skill_owners.get(dname)
            elif dkind == "routine":
                target = routine_owners.get(dname)
            if target in valid_set and target not in edges:
                edges.append(target)
        graph[pname] = edges

    cycle_errors: dict[str, dict] = {}
    for pname in sorted(valid):
        cycle = _find_cycle_from(pname, graph)
        if cycle is not None:
            m = valid[pname]
            cycle_errors[pname] = {
                "name": pname,
                "label": m["label"],
                "version": m["version"],
                "description": m["description"],
                "ok": False,
                "error": "dependency cycle: %s" % " -> ".join(cycle),
                "tools": [],
                "tool_defs": [],
                "google_scopes": [],
                "remember_default": m["remember_default"],
                "depends": list(m["depends"]),
            }
    return cycle_errors


def _reload_skillbook() -> None:
    """Reload the skillbook alongside apps load/reload. Never raises."""
    try:
        import rivia_skillbook as skillbook
        skillbook.load_skills()
    except Exception as e:  # noqa: BLE001
        print(
            "rivia: skillbook did not load (%s); everything else keeps running." % type(e).__name__,
            file=sys.stderr,
        )


def _reload_routines() -> None:
    """Reload routines alongside apps and skillbook load/reload. Never raises."""
    try:
        import rivia_routines as routines
        routines.load_routines()
    except Exception as e:  # noqa: BLE001
        print(
            "rivia: routines did not load (%s); everything else keeps running." % type(e).__name__,
            file=sys.stderr,
        )


def load_all() -> list[dict]:
    """Discover, validate and load every app under apps_dir(). Never raises."""
    _cleanup_all_apps()
    try:
        _recover_stuck_pending()
    except Exception:  # noqa: BLE001
        pass
    reloaded_extras = False
    try:
        if not apps_enabled():
            return []
        root = apps_dir()
        if not os.path.isdir(root):
            return []
        try:
            entries = sorted(os.listdir(root))
        except OSError as e:
            print(
                "rivia: apps folder could not be read (%s); everything else keeps running." % type(e).__name__,
                file=sys.stderr,
            )
            return []
        candidates: list[tuple[str, str]] = []
        for entry in entries:
            if entry.startswith(".") or entry == "__pycache__":
                continue
            folder = os.path.join(root, entry)
            if not os.path.isdir(folder) or os.path.islink(folder):
                continue
            if not os.path.isfile(os.path.join(folder, "manifest.json")):
                continue
            candidates.append((entry, folder))

        cycle_errors = _detect_dependency_cycles(candidates)
        for entry, folder in candidates:
            if entry in cycle_errors:
                rec = cycle_errors[entry]
                _APPS.append(rec)
                print(
                    "rivia: app %s did not load (%s); everything else keeps running." % (entry, rec["error"]),
                    file=sys.stderr,
                )
            else:
                _APPS.append(_load_one(entry, folder))

        _reload_skillbook()
        _reload_routines()
        reloaded_extras = True
        return loaded()
    finally:
        if not reloaded_extras:
            _reload_skillbook()
            _reload_routines()


def loaded() -> list[dict]:
    """Summary of each discovered app for the Server Hub: live switch state, dependencies and data size."""
    import rivia_toggles as toggles

    out: list[dict] = []
    for rec in _APPS:
        name = rec["name"]
        ok_flag = bool(rec["ok"])
        sw_on = bool(toggles.runs("app.%s" % name)) if ok_flag else False
        dep_list = [dict(d) for d in (rec.get("depends") or ())]
        dep_met, dep_missing = depends_status(name)
        tool_untrusted = (
            {t["name"]: bool(t.get("untrusted_output", False)) for t in (rec.get("tool_defs") or [])}
            if ok_flag else {}
        )
        out.append({
            "name": name,
            "label": rec["label"],
            "version": rec["version"],
            "ok": ok_flag,
            "error": rec["error"],
            "switch": sw_on,
            "tools": list(rec["tools"]),
            "untrusted_output": tool_untrusted,
            "data_bytes": _app_data_bytes(name),
            "depends": dep_list,
            "depends_met": dep_met,
            "missing": dep_missing,
        })
    return out


# ---------- Phone Apps screen payload (D) ----------

def screen_view(*, now=None) -> dict:
    """Data for GET /phone/v1/screens/apps. No message text, no args, no tokens."""
    import rivia_apps_settings as apps_settings
    import rivia_google as google
    import rivia_skills as skills
    import rivia_toggles as toggles

    try:
        stored_modes = skills.read_modes()
    except Exception:  # noqa: BLE001
        stored_modes = {}
    try:
        granted = google.granted_scopes()
    except Exception:  # noqa: BLE001
        granted = set()

    items = []
    for rec in _APPS:
        name = rec["name"]
        ok_flag = bool(rec["ok"])
        switch_id = "app.%s" % name
        if ok_flag and switch_id in toggles.BY_ID:
            try:
                sw_state = toggles.states(only=switch_id)[switch_id][0]
            except Exception:  # noqa: BLE001
                sw_state = "off"
        else:
            sw_state = "off"
        needs = list(rec.get("google_scopes") or [])
        missing = [s for s in needs if s not in granted]
        dep_list = [dict(d) for d in (rec.get("depends") or ())]
        dep_met, dep_missing = depends_status(name)
        unlocked_set = set(apps_settings.get_unlocked(name)) if ok_flag else set()
        tool_list = []
        if ok_flag:
            for t in rec.get("tool_defs") or []:
                tname = t["name"]
                locked = t["kind"] == "acts" and tname not in unlocked_set
                mode = 0 if locked else int(stored_modes.get("tool:%s" % tname, 1))
                tool_list.append({
                    "name": tname,
                    "kind": t["kind"],
                    "summary": t["summary"],
                    "mode": mode,
                    "locked": locked,
                    "budget_s": int(t["time_budget_s"]),
                    "untrusted_output": bool(t.get("untrusted_output", False)),
                })
        items.append({
            "name": name,
            "label": rec["label"],
            "version": rec["version"],
            "description": rec.get("description") or "",
            "loaded": ok_flag,
            "error": rec["error"],
            "switch": {"id": switch_id, "state": sw_state},
            "remember": _effective_remember(name, default=rec.get("remember_default", "none")),
            "google": {"needs": needs, "missing": missing},
            "depends": dep_list,
            "depends_met": dep_met,
            "missing": dep_missing,
            "tools": tool_list,
        })

    return {
        "ok": True,
        "apps": items,
        "pending_count": pending_count(now=now),
    }
