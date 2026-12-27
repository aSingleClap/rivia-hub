# rivia_connectors.py (core): plug-and-play connector discovery, validation, import guard, loader,
# tool wrapper (remember/day-log, acting-tool Confirm flow, Google permission replies),
# pending action store (core.db connector_pending), and Connectors screen view.
#
# Each connector lives in tablet/connectors/<name>/ (or $RIVIA_CONNECTORS_DIR/<name>/) with a manifest.json and its own
# Python module. load_all() runs from rivia_server.build_doors() before rivia_registry.install_on():
#   1. Validates manifest.json (strict keys, connector name, module path, tool names, budgets, kinds, summary_fn).
#   2. Parses every .py in the connector folder with ast and refuses any disallowed import BEFORE executing.
#   3. Loads the module via importlib.util.spec_from_file_location under "rivia_connector_<name>" (never sys.path).
#   4. Wraps every tool in one loader-made wrapper (functools.wraps, plain sync, same signature) and
#      dry-runs FastMCP registration before touching the registry or toggles.
#   5. Registers the connector's off-by-default switch ("connector.<name>", layer 10) and each tool in rivia_registry.
#
# HONEST WORDING (T155 round 3): connector code is checked when it loads and runs inside Rivia. The check stops accidents
# and careless code. It is not a sandbox: a hostile author who also gets past Jordan's review could still find a way.
# Limits the reviewers found and that remain: allowed functions can still do what they do at run time; a connector may
# start threads or timers with allowed modules; the check is on the parsed code, so code built at run time from allowed
# parts is not seen; the kit itself is trusted code; reading tools can still send GETs that have effects on the far side.
#
# Isolation rule: any broken connector is skipped, cleaned up, logged once to stderr, and reported in loaded()
# for the Server Hub. Nothing a connector does can stop the server.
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

import rivia_agent_pause as agent_pause
import rivia_connector_compat as compat
from rivia_connector_settings import CONNECTOR_NAME_RE
import rivia_paths
import rivia_store as store
import rivia_taint as taint
import rivia_action_gate as gate

TOOL_NAME_RE = re.compile(r"^[a-z0-9_]{3,64}$")
DEPEND_NAME_RE = re.compile(r"^[a-z0-9_]{1,64}$")
REMEMBER_DEFAULTS = ("details", "note", "none")
MIN_BUDGET_S = 1
MAX_BUDGET_S = 25
MAX_DEPENDS = 20

PENDING_TTL_S = 10 * 60
TAINT_TTL_S = taint.TTL_S
TAINT_SUMMARY_PREFIXES = {
    "calendar_invite": "(after reading your calendar) ",
    "email": "(after reading email) ",
    "notification": "(after reading a notification) ",
    "agent_answer": "(after reading an agent's answer) ",
    "routine_note": "(after reading a routine note) ",
    "maps": "(after reading Maps) ",
    taint.DEFAULT_SOURCE: "(after reading outside text) ",
}
PENDING_KEEP_DAYS = 7
PENDING_MAX_ROWS = 200
RUNNING_STUCK_S = 120
CONFIRM_DOOR = "app_button"
CONFIRM_SAY = "Ask him to tap Confirm on the card in the chat; nothing has changed yet."
GOOGLE_PERM_SAY = "Ask him to approve the Google permission when the app asks."
_DECIDED_STATES_SQL = "('confirmed', 'declined', 'expired', 'failed')"

PENDING_SCHEMA = """
create table if not exists connector_pending(
    id text primary key,
    connector text not null,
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
create index if not exists connector_pending_state on connector_pending(state, expires_at);
create index if not exists connector_pending_created on connector_pending(created_at);
"""

# Tracks which connector is currently executing inside the loader wrapper or a confirmed run.
_CURRENT_CONNECTOR: contextvars.ContextVar[str | None] = contextvars.ContextVar("rivia_current_connector", default=None)

# The kind ("reads" or "acts") of the tool now running. The kit reads it: while a reads tool (or any summary_fn) runs,
# every kit request is GET-only (T155 round 2: reading tools can't change anything).
_CURRENT_KIND: contextvars.ContextVar[str | None] = contextvars.ContextVar("rivia_current_tool_kind", default=None)

# Testable clock hook (tests may replace connectors.NOW or pass now=... explicitly).
NOW = time.time

# ---- The connector allow-list (T155 round 3). Ban lists lost twice; the loader now checks what a connector MAY use. ----
# Connector code is checked when it loads and runs inside Rivia. The check stops accidents and careless code. It is not
# a sandbox: a hostile author who also gets past Jordan's review could still find a way.
ALLOWED_MODULES = frozenset({
    "json", "re", "math", "time", "datetime", "zoneinfo", "html", "html.parser", "email.utils", "email.header", "base64",
    "hashlib", "urllib.parse", "collections", "itertools", "functools", "dataclasses", "enum", "string", "textwrap",
    "unicodedata", "decimal", "statistics", "typing", "__future__", "rivia_appkit",
})
_ALLOWED_PACKAGES = frozenset({"email", "urllib"})   # only as the front of an allowed module (email.utils, urllib.parse)
# The kit names a connector may use. Anything else on the kit (connector_dir, _private names, new helpers) is refused
# until a person reviews it and adds it here.
KIT_PUBLIC = frozenset({
    "ok", "fail", "now", "today", "switch_on", "google_request", "google_next_page", "maps_request",
    "quiet_hours_end", "open_db", "read_text", "own_google_file", "describe_script", "script_files",
})
# Builtins refused anywhere, even as a bare name.
REFUSED_BUILTINS = frozenset({
    "open", "exec", "eval", "compile", "__import__", "globals", "locals", "vars", "input", "breakpoint", "memoryview",
    "help", "exit", "quit", "copyright", "credits", "license",
})
GUARDED_BUILTINS = frozenset({"getattr", "setattr", "delattr", "hasattr"})   # only getattr(x, "plain_name"...)
FRAME_ATTRS = frozenset({
    "f_globals", "f_locals", "f_builtins", "f_back", "f_code", "gi_frame", "gi_code", "cr_frame", "cr_code",
    "ag_frame", "ag_code", "tb_frame", "tb_next", "co_code", "func_globals", "mro",
})
_ALLOWED_DUNDER_DEFS = frozenset({
    "__init__", "__str__", "__repr__", "__eq__", "__hash__", "__enter__", "__exit__", "__iter__", "__next__", "__len__",
})
# Names that are not public API of an allowed module even though dir() lists them.
_NOT_PUBLIC = {"string": {"Formatter"}}
_PUBLIC_CACHE: dict[str, frozenset[str]] = {}


def _public_names() -> dict[str, frozenset[str]]:
    """The one table: for each allowed module, the public documented names (its __all__, else its non-underscore names
    that are not themselves modules). Built once from the real modules, so a module's own imports (re.sre_compile,
    functools.sys, dataclasses.sys, json.decoder) are never on it."""
    if not _PUBLIC_CACHE:
        import types
        for name in sorted(ALLOWED_MODULES):
            if name == "rivia_appkit":
                _PUBLIC_CACHE[name] = KIT_PUBLIC
                continue
            mod = importlib.import_module(name)
            names = getattr(mod, "__all__", None)
            if names is None:
                names = [n for n in dir(mod)]
            keep = {n for n in names
                    if not n.startswith("_") and not isinstance(getattr(mod, n, None), types.ModuleType)}
            if name == "__future__":
                keep = {n for n in dir(mod) if not n.startswith("_") and n[0].islower()}
            _PUBLIC_CACHE[name] = frozenset(keep - _NOT_PUBLIC.get(name, set()))
    return _PUBLIC_CACHE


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
DEPEND_KINDS = frozenset({"connector", "tool", "skill", "routine"})
TOOL_KEYS = frozenset({
    "name",
    "fn",
    "kind",
    "time_budget_s",
    "description",
    "summary",
})
OPTIONAL_TOOL_KEYS = frozenset({"summary_fn", "needs_scopes", "untrusted_output", "action_kind", "check_fn"})

# Cached per-connector load results and tool runner records from the most recent load_all() run.
_CONNECTORS: list[dict] = []
_TOOL_RUNNERS: dict[str, dict] = {}


def _taint_now(now=None) -> float | None:
    """Honor an explicit now or an overridden connectors.NOW, else defer to rivia_taint.NOW."""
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


def connectors_enabled() -> bool:
    """Master env switch: RIVIA_CONNECTORS in ('0', 'false', 'off', 'no') disables loading all connectors."""
    return compat.env_enabled_allows("RIVIA_CONNECTORS")


def connectors_dir() -> str:
    """Where connector folders live: $RIVIA_CONNECTORS_DIR or <CODE_ROOT>/connectors."""
    override = compat.env_dir("RIVIA_CONNECTORS_DIR")
    if override:
        return override
    return os.path.join(rivia_paths.CODE_ROOT, "connectors")


def _rivia_data_root() -> str:
    return os.path.expanduser(os.environ.get("RIVIA_DIR", "~/rivia"))


_WAVE2_WORD_SEGMENTS = frozenset({"import", "projects", "notebooks", "plugins", "health", "email", "research", "history", "routines", "gate"})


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


def validate_manifest(manifest: dict, connector_folder: str, *, folder_name: str | None = None) -> dict:
    """Validate a connector's manifest.json dict against all connector-system rules.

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
    if not isinstance(name, str) or not CONNECTOR_NAME_RE.match(name):
        raise ValueError("bad connector name %r (must be 2-24 lowercase letters, digits or underscores)" % (name,))

    expected = folder_name if folder_name is not None else os.path.basename(os.path.abspath(connector_folder))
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
    norm_connector_scopes: list[str] = []
    for s in scopes:
        cs = s.strip()
        if "/auth/drive" in cs.lower():
            raise ValueError("google_scopes must not request Google Drive access (%r)" % (s,))
        if cs not in norm_connector_scopes:
            norm_connector_scopes.append(cs)
    connector_scope_set = set(norm_connector_scopes)

    module = manifest["module"]
    if not isinstance(module, str) or not module.strip() or not module.endswith(".py"):
        raise ValueError("module %r must be a .py file inside the connector folder" % (module,))
    abs_folder = os.path.abspath(connector_folder)
    real_folder = os.path.realpath(abs_folder)
    abs_mod = os.path.abspath(os.path.join(abs_folder, module))
    real_mod = os.path.realpath(abs_mod)
    if (
        not abs_mod.startswith(abs_folder + os.sep)
        or not real_mod.startswith(real_folder + os.sep)
        or os.path.islink(abs_mod)
        or not os.path.isfile(abs_mod)
    ):
        raise ValueError("module %r is not a .py file inside the connector folder" % (module,))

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
        import rivia_trust as trust
        for reviewed_conn in trust.REVIEWED_ACTING_TOOLS:
            if name != reviewed_conn and tname.startswith(reviewed_conn + "_"):
                raise ValueError("tool name %r collides with the reviewed %s connector's tools" % (tname, reviewed_conn))
        banned = trust.banned_tool(tname)
        if banned is not None:
            raise ValueError("tool name %r is a hard limit (%s) and can never be a tool: %s"
                             % (tname, banned, trust.HARD_LIMITS[banned]))
        if not tname.startswith(prefix) or len(tname) <= len(prefix):
            raise ValueError("tool name %r must start with %r" % (tname, prefix))
        if not TOOL_NAME_RE.match(tname):
            raise ValueError("tool name %r must use lowercase letters, digits and underscores" % (tname,))
        lower = tname.lower()
        if "phone" in lower:
            raise ValueError("tool name %r must not contain 'phone'" % (tname,))
        # Wave 2 added plain-word routes (import, email, health, research...). Those only count when the tool's whole
        # name after its prefix is that word, so gmail_read_email and gmail_check_important stay fine.
        hit_segs = sorted(seg for seg in phone_segs
                          if (lower[len(prefix):] == seg if seg in _WAVE2_WORD_SEGMENTS else seg in lower))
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
                if cs not in connector_scope_set:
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

        # T253: optional pre-card check for an acting tool (same signature rules as summary_fn).
        cfn_name = t.get("check_fn")
        if cfn_name is not None:
            if kind != "acts":
                raise ValueError("tool %r declares check_fn but is not an acting tool" % (tname,))
            if not isinstance(cfn_name, str) or not cfn_name.isidentifier():
                raise ValueError("tool %r has invalid check_fn %r" % (tname, cfn_name))

        # T159: what kind of action an acting tool is (the gate's policy per kind). Missing or unknown = "other".
        raw_akind = t.get("action_kind")
        if raw_akind is not None and not isinstance(raw_akind, str):
            raise ValueError("tool %r action_kind must be a string" % (tname,))
        action_kind = raw_akind if raw_akind in gate.KINDS else "other"

        norm_tools.append({
            "name": tname,
            "fn": fn_name,
            "kind": kind,
            "time_budget_s": budget,
            "description": desc.strip(),
            "summary": summary.strip(),
            "summary_fn": sfn_name,
            "check_fn": cfn_name,
            "needs_scopes": norm_needs,
            "untrusted_output": untrusted_output,
            "action_kind": action_kind,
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
            dunknown = sorted(k for k in dkeys if not compat.is_accepted_depend_kind(k, DEPEND_KINDS))
            if dunknown:
                raise ValueError("depends #%d has unknown key(s): %s" % (idx, ", ".join(dunknown)))
            if len(dkeys) != 1:
                raise ValueError("depends #%d must have exactly one of: connector, tool, skill, routine" % idx)
            raw_dkind = next(iter(dkeys))
            dkind = compat.normalize_depend_kind(raw_dkind)
            dname = item[raw_dkind]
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
        "google_scopes": norm_connector_scopes,
        "tools": norm_tools,
        "depends": norm_depends,
    }


def _own_module_names(connector_folder: str) -> set[str]:
    """Module/package names belonging to the connector itself inside connector_folder."""
    own: set[str] = set()
    try:
        for entry in os.listdir(connector_folder):
            if entry in ("__pycache__", "tests") or entry.startswith("."):
                continue
            full = os.path.join(connector_folder, entry)
            if entry.endswith(".py") and os.path.isfile(full):
                own.add(entry[:-3])
            elif os.path.isdir(full):
                own.add(entry)
    except OSError:
        pass
    return own


def scan_py_imports(py_path: str, connector_folder: str, *, allow_own: set[str] | None = None) -> list[str]:
    """Return every violation of the connector allow-list in one module .py file, each naming its line.

    HONEST WORDING (T155 round 3): connector code is checked when it loads and runs inside Rivia. The check stops
    accidents and careless code. It is not a sandbox: a hostile author who also gets past Jordan's review could still
    find a way. What it does: only the imports in ALLOWED_MODULES (and the connector's own files), a module name used
    only as module.public_name (PUBLIC_NAMES), no bare modules, no builtin that opens files or runs code, no
    double-underscore names, and from the kit only KIT_PUBLIC. What it can't see: what an allowed function does with
    values at run time, other threads or timers the connector starts with an allowed module, and anything a kit
    function itself does (the kit is reviewed code).
    """
    with open(py_path, encoding="utf-8") as fh:
        source = fh.read()
    tree = ast.parse(source, filename=py_path)
    rivia_mods = _rivia_code_module_names()
    folder_names = set(rivia_paths.FOLDERS)
    own = _own_module_names(connector_folder) if allow_own is None else allow_own
    public = _public_names()

    violations: list[str] = []

    def bad(node, msg):
        violations.append("line %s: %s" % (getattr(node, "lineno", "?"), msg))

    parents: dict[ast.AST, ast.AST] = {}
    for p in ast.walk(tree):
        for c in ast.iter_child_nodes(p):
            parents[c] = p

    imported: set[str] = set()          # every dotted module path imported in this file (and its parents)
    bindings: dict[str, str] = {}       # local name -> dotted module path it stands for
    own_bindings: set[str] = set()
    ok_import_froms: set[str] = set()

    def mod_ok(name: str) -> bool:
        return name in ALLOWED_MODULES or name in _ALLOWED_PACKAGES

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                name = alias.name
                top = name.split(".")[0]
                if top in own and top not in ALLOWED_MODULES:
                    own_bindings.add(alias.asname or top)
                    continue
                if name not in ALLOWED_MODULES:
                    bad(node, "import %s is not on the allowed list" % name)
                    continue
                parts = name.split(".")
                for i in range(1, len(parts) + 1):
                    imported.add(".".join(parts[:i]))
                if alias.asname:
                    bindings[alias.asname] = name
                else:
                    bindings[parts[0]] = parts[0]
        elif isinstance(node, ast.ImportFrom):
            if node.level and node.level > 0:
                if node.module:
                    top = node.module.split(".")[0]
                    if top.startswith("rivia_") or top in rivia_mods or top in folder_names:
                        bad(node, "relative import of Rivia module %s" % node.module)
                for alias in node.names:
                    own_bindings.add(alias.asname or alias.name)
                continue
            mod = node.module or ""
            top = mod.split(".")[0]
            if top in own and top not in ALLOWED_MODULES:
                for alias in node.names:
                    own_bindings.add(alias.asname or alias.name)
                continue
            if mod not in ALLOWED_MODULES and mod not in _ALLOWED_PACKAGES:
                bad(node, "import from %s is not on the allowed list" % mod)
                continue
            for alias in node.names:
                if alias.name == "*":
                    bad(node, "import * is not allowed")
                    continue
                sub = "%s.%s" % (mod, alias.name)
                if sub in ALLOWED_MODULES:
                    parts = sub.split(".")
                    for i in range(1, len(parts) + 1):
                        imported.add(".".join(parts[:i]))
                    bindings[alias.asname or alias.name] = sub
                elif alias.name in public.get(mod, ()):
                    ok_import_froms.add(alias.asname or alias.name)
                else:
                    bad(node, "%s.%s is not a public name on the allowed list" % (mod, alias.name))

    for name in list(bindings):
        if name in own_bindings:
            bad(tree, "name %s is used for both an allowed module and the connector's own file" % name)

    allowed_dunder_defs = _ALLOWED_DUNDER_DEFS
    for node in ast.walk(tree):
        # ---- names ----
        if isinstance(node, ast.Name):
            if node.id.startswith("__"):
                bad(node, "the name %s is not allowed" % node.id)
            elif node.id in REFUSED_BUILTINS:
                bad(node, "%s is not allowed in a connector" % node.id)
            elif node.id in GUARDED_BUILTINS:
                par = parents.get(node)
                good = (isinstance(par, ast.Call) and par.func is node and len(par.args) >= 2
                        and isinstance(par.args[1], ast.Constant) and isinstance(par.args[1].value, str)
                        and not par.args[1].value.startswith("_")
                        and not (isinstance(par.args[0], ast.Name) and par.args[0].id in bindings))
                if not good:
                    bad(node, "%s is only allowed with a plain name that doesn't start with _ on a plain value" % node.id)
            if node.id in bindings:
                if not isinstance(node.ctx, ast.Load):
                    bad(node, "the module name %s can't be reassigned" % node.id)
                    continue
                path, cur, ended_on_module = bindings[node.id], node, True
                while True:
                    par = parents.get(cur)
                    if not (isinstance(par, ast.Attribute) and par.value is cur):
                        break
                    cand = "%s.%s" % (path, par.attr)
                    if cand in imported:
                        path, cur = cand, par
                        continue
                    if par.attr in public.get(path, ()):
                        ended_on_module = False
                        break
                    bad(par, "%s.%s is not a public name of %s" % (path, par.attr, path))
                    ended_on_module = False
                    break
                else:
                    pass
                if ended_on_module:
                    bad(node, "the module %s is used bare (only module.name is allowed)" % path)
        elif isinstance(node, ast.arg):
            if node.arg in bindings or node.arg in REFUSED_BUILTINS or node.arg.startswith("__"):
                bad(node, "the argument name %s is not allowed" % node.arg)
        elif isinstance(node, ast.keyword):
            if node.arg and node.arg.startswith("__"):
                bad(node, "the keyword %s is not allowed" % node.arg)
        # ---- attributes ----
        elif isinstance(node, ast.Attribute):
            a = node.attr
            if a.startswith("__"):
                par = parents.get(node)
                is_super_init = (a == "__init__" and isinstance(node.value, ast.Call)
                                 and isinstance(node.value.func, ast.Name) and node.value.func.id == "super")
                if not is_super_init:
                    bad(node, "the attribute %s is not allowed" % a)
            elif a in FRAME_ATTRS:
                bad(node, "the attribute %s is not allowed" % a)
            elif a.startswith("_") and not (isinstance(node.value, ast.Name) and node.value.id in ("self", "cls")):
                bad(node, "the private attribute %s is not allowed" % a)
            if a in ("format", "format_map"):
                recv = node.value
                if not (isinstance(recv, ast.Constant) and isinstance(recv.value, str)
                        and not re.search(r"\{[^{}]*[.\[]\s*_", recv.value)):
                    bad(node, ".%s is only allowed on a plain string with no private fields" % a)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if node.name.startswith("__") and node.name not in allowed_dunder_defs:
                bad(node, "defining %s is not allowed" % node.name)
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            pass
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            lower = node.value.lower()
            for lit in _TRIPWIRE_LITERALS:
                if lit in lower:
                    bad(node, "string literal %r is not allowed" % lit)
    return violations


def check_connector_imports(connector_folder: str) -> None:
    """AST-check the connector's module files under connector_folder (skipping __pycache__ and <connector>/tests/).
    Raises ValueError on any violation."""
    own = _own_module_names(connector_folder)
    abs_root = os.path.abspath(connector_folder)
    for root, dirs, files in os.walk(connector_folder):
        if os.path.abspath(root) == abs_root:
            dirs[:] = sorted(d for d in dirs if d not in ("__pycache__", "tests"))
        else:
            dirs[:] = sorted(d for d in dirs if d != "__pycache__")
        for f in sorted(files):
            if not f.endswith(".py"):
                continue
            full = os.path.join(root, f)
            bad = scan_py_imports(full, connector_folder, allow_own=own)
            if bad:
                rel = os.path.relpath(full, connector_folder)
                raise ValueError("%s: %s" % (rel, "; ".join(bad)))


def _cleanup_connector(name: str) -> None:
    """Remove any registry tools, layer-10 switch, runners, and loaded sys.modules entry for one connector."""
    import rivia_registry as registry
    import rivia_toggles as toggles

    source_tag = "connector:%s" % name
    registry.REGISTRY[:] = [e for e in registry.REGISTRY if e.source != source_tag]
    for tname in [k for k, v in list(_TOOL_RUNNERS.items()) if v.get("connector") == name]:
        _TOOL_RUNNERS.pop(tname, None)
    toggles.remove_connector_switch(name)
    _CONNECTOR_FOLDERS.pop(name, None)
    sys.modules.pop("rivia_connector_%s" % name, None)


def _cleanup_all_connectors() -> None:
    """Remove all previously loaded connector tools, switches, runners and modules before a fresh load_all()."""
    import rivia_registry as registry
    import rivia_toggles as toggles

    registry.REGISTRY[:] = [e for e in registry.REGISTRY if not e.source.startswith("connector:")]
    _TOOL_RUNNERS.clear()
    conn_ids = [p["id"] for p in toggles.P if p["layer"] == 10 and p["id"].startswith("connector.")]
    for pid in conn_ids:
        toggles.remove_connector_switch(pid[len("connector."):])
    for mod_name in [m for m in list(sys.modules) if m.startswith("rivia_connector_")]:
        sys.modules.pop(mod_name, None)
    _CONNECTORS.clear()
    clear_taint()


def _connector_data_bytes(name: str) -> int:
    """Total bytes in ~/rivia/connectors/<name>/ (falling back to legacy folder) without ever creating it."""
    if not isinstance(name, str) or not CONNECTOR_NAME_RE.match(name):
        return 0
    folder = compat.existing_data_dir(_rivia_data_root(), name)
    if folder is None:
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
    """Clean up any partial connector state and record a top-level loader failure under name '*' for the Hub."""
    try:
        _cleanup_all_connectors()
    except Exception:  # noqa: BLE001
        _CONNECTORS.clear()
        _TOOL_RUNNERS.clear()
    _CONNECTORS[:] = [{
        "name": "*",
        "label": "Connectors loader",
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
    """Connectors support plain sync functions without *args or **kwargs."""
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
    """Dry-run registration on a throwaway FastMCP instance so any registration error refuses the connector here."""
    if not resolved:
        return
    from fastmcp import FastMCP

    dry = FastMCP("rivia-connector-dryrun")
    for t, fn in resolved:
        dry.tool(name=t["name"], description=t["description"])(fn)


# ---------- Read-only connector metadata lookups ----------

def _connector_record(name: str) -> dict | None:
    for rec in _CONNECTORS:
        if rec["name"] == name:
            return rec
    return None


def is_loaded(name: str) -> bool:
    rec = _connector_record(name)
    return bool(rec and rec["ok"])


_CONNECTOR_FOLDERS: dict[str, str] = {}   # connector name -> the folder it was loaded from (this run)


def is_installed_connector(name: str) -> bool:
    """True when the loaded connector `name` was loaded from the installed connectors folder (CODE_ROOT/connectors/<name>)
    under exactly that folder name. A look-alike elsewhere is not the reviewed one."""
    folder = _CONNECTOR_FOLDERS.get(name)
    if not folder:
        return False
    installed = os.path.join(rivia_paths.CODE_ROOT, "connectors", name)
    return os.path.basename(folder) == name and os.path.realpath(folder) == os.path.realpath(installed)


def code_hash(connector_name: str) -> str | None:
    """A hash of the connector's code files (every file in its folder except tests/ and __pycache__), or None when the
    connector isn't loaded. A Confirm card remembers it, so a card made for old code can't run new code."""
    import hashlib as _hashlib
    folder = _CONNECTOR_FOLDERS.get(connector_name)
    if not folder or not os.path.isdir(folder):
        return None
    h = _hashlib.sha256()
    for root, dirs, files in os.walk(folder):
        dirs[:] = sorted(d for d in dirs if d not in ("__pycache__", "tests"))
        for f in sorted(files):
            full = os.path.join(root, f)
            h.update(os.path.relpath(full, folder).encode())
            try:
                with open(full, "rb") as fh:
                    h.update(fh.read())
            except OSError:
                h.update(b"?")
    return h.hexdigest()


def current_tool_kind() -> str | None:
    """'reads' or 'acts' for the tool executing now; 'reads' while a summary_fn runs; else None."""
    return _CURRENT_KIND.get()


def current_connector() -> str | None:
    """The connector name currently executing inside a tool call or confirmed run, else None."""
    return _CURRENT_CONNECTOR.get()


def connector_label(name: str) -> str:
    rec = _connector_record(name)
    if rec and rec.get("label"):
        return rec["label"]
    if isinstance(name, str) and name.strip():
        return name.strip().replace("_", " ").title()
    return "Connector"


def connector_remember_default(name: str) -> str:
    rec = _connector_record(name)
    if rec and rec.get("remember_default") in REMEMBER_DEFAULTS:
        return rec["remember_default"]
    return "none"


def declared_google_scopes() -> set[str]:
    """Union of manifest google_scopes across every loaded (ok=True) connector."""
    out: set[str] = set()
    for rec in _CONNECTORS:
        if rec.get("ok"):
            for s in rec.get("google_scopes") or ():
                if isinstance(s, str) and s.strip():
                    out.add(s.strip())
    return out


def connector_google_scopes(name: str) -> list[str] | None:
    """Manifest google_scopes for a loaded connector, or None if the connector is not loaded."""
    rec = _connector_record(name)
    if not rec or not rec.get("ok"):
        return None
    return list(rec.get("google_scopes") or ())


def connector_tool_kind(connector_name: str, tool_name: str) -> str | None:
    """Return 'reads' or 'acts' for a tool belonging to a loaded connector, else None."""
    rec = _connector_record(connector_name)
    if not rec or not rec.get("ok"):
        return None
    for t in rec.get("tool_defs") or ():
        if t.get("name") == tool_name:
            return t.get("kind")
    return None


def tool_action_kind(tool_name: str) -> str:
    """The gate's kind for a loaded connector tool (add_own ... other). Anything unknown is 'other'."""
    runner = _TOOL_RUNNERS.get(tool_name)
    kind = runner.get("action_kind") if isinstance(runner, dict) else None
    return kind if isinstance(kind, str) and kind else "other"


def connector_depends(name: str) -> list[dict[str, str]]:
    """Declared dependency list for a connector (empty list if none or unknown)."""
    rec = _connector_record(name)
    if not rec:
        return []
    return [dict(d) for d in (rec.get("depends") or ())]


def depends_status(connector_name: str, *, _visiting: frozenset[str] | None = None) -> tuple[bool, list[str]]:
    """Evaluate a connector's dependency list live in plain code.

    Returns (depends_met: bool, missing: list[str]).
    Never raises and never changes any switch or setting.
    """
    rec = _connector_record(connector_name)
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

    visiting = (_visiting or frozenset()) | {connector_name}
    missing: list[str] = []

    for dep in deps:
        if not isinstance(dep, dict) or len(dep) != 1:
            continue
        dkind, dname = next(iter(dep.items()))
        dkind = compat.normalize_depend_kind(dkind)
        if dkind == "connector":
            crec = _connector_record(dname)
            if crec is None or not crec.get("ok"):
                missing.append("connector %s (not loaded)" % dname)
            elif "connector.%s" % dname not in toggles.BY_ID or not toggles.runs("connector.%s" % dname):
                missing.append("connector %s (off)" % dname)
            elif dname in visiting:
                missing.append("connector %s (dependency cycle)" % dname)
            else:
                sub_ok, _sub_missing = depends_status(dname, _visiting=visiting)
                if not sub_ok:
                    missing.append("connector %s (unmet dependencies)" % dname)
        elif dkind == "tool":
            entry = registry.entry_by_name(dname)
            if entry is None:
                missing.append("tool %s (not found)" % dname)
            else:
                owner = entry.source[len("connector:"):] if (isinstance(entry.source, str) and entry.source.startswith("connector:")) else None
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


def depends_met(connector_name: str, *, _visiting: frozenset[str] | None = None) -> bool:
    """True when every declared dependency of connector_name is currently met."""
    met, _missing = depends_status(connector_name, _visiting=_visiting)
    return met


def unmet_reply(connector_name: str) -> dict | None:
    """If connector_name has unmet dependencies, return the uniform 'needs' refusal dict, else None."""
    met, missing = depends_status(connector_name)
    if met:
        return None
    what = ", ".join(missing) if missing else "its dependencies"
    return {
        "ok": False,
        "code": "needs",
        "say": "%s needs %s" % (connector_name, what),
    }


def is_untrusted_tool(connector_name: str | None, tool_name: str | None = None) -> bool:
    """True when a tool (or connector) is declared untrusted_output in loaded manifests (or manifest.json on disk)."""
    if isinstance(tool_name, str) and tool_name in _TOOL_RUNNERS:
        return bool(_TOOL_RUNNERS[tool_name].get("untrusted_output", False))
    if isinstance(connector_name, str) and connector_name:
        rec = _connector_record(connector_name)
        if rec and rec.get("ok"):
            defs = rec.get("tool_defs") or []
            if isinstance(tool_name, str) and tool_name:
                for t in defs:
                    if t.get("name") == tool_name:
                        return bool(t.get("untrusted_output", False))
                return False
            return any(bool(t.get("untrusted_output", False)) for t in defs)
        if CONNECTOR_NAME_RE.match(connector_name):
            candidates = [os.path.join(connectors_dir(), connector_name, "manifest.json")]
            code_manifest = os.path.join(rivia_paths.CODE_ROOT, "connectors", connector_name, "manifest.json")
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
    """Choose the taint source label from a tool reply or its connector metadata."""
    raw_src = reply.get("source") if isinstance(reply, dict) else None
    if taint.is_valid_source(raw_src):
        return raw_src
    connector_name = runner.get("connector")
    if connector_name == "gmail":
        return "email"
    if connector_name == "calendar":
        return "calendar_invite"
    if taint.is_valid_source(connector_name):
        return connector_name
    return taint.DEFAULT_SOURCE


def is_tool_unlocked(connector_name: str, tool_name: str) -> bool:
    """True when an acting tool is unlocked in connector settings. Fail-closed."""
    import rivia_connector_settings as connector_settings

    return connector_settings.is_unlocked(connector_name, tool_name)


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

def _effective_remember(connector_name: str, default: str | None = None) -> str:
    import rivia_connector_settings as connector_settings

    fb = default if default in REMEMBER_DEFAULTS else connector_remember_default(connector_name)
    return connector_settings.get_remember(connector_name, default=fb)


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
    connector_name: str,
    tool_name: str,
    note: str | None,
    details: str | None = None,
    *,
    connector_label_str: str | None = None,
    remember_default: str | None = None,
    extra_meta: dict | None = None,
    now=None,
) -> int:
    """Write a kind='tool' row to today.db via rivia_memory.log_tool under l9 and the connector's remember setting."""
    if _in_practice_mode():
        return 0
    try:
        remember = _effective_remember(connector_name, default=remember_default)
        text = _format_log_text(remember, note, details)
        if not text:
            return 0
        import rivia_memory as memory

        meta = {
            "connector": connector_name,
            "tool": tool_name,
            "remember": remember,
            "label": connector_label_str or connector_label(connector_name),
        }
        if isinstance(extra_meta, dict):
            for k, v in extra_meta.items():
                if k not in ("connector", "tool", "remember"):
                    meta[k] = v
        return memory.log_tool(connector_name, tool_name, text, meta=meta, now=_now(now))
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
            row = con.execute(
                "select 1 from sqlite_master where type='table' and name in (?, ?)",
                ("connector_pending", compat.LEGACY_PENDING_TABLE),
            ).fetchone()
            return row is not None
        finally:
            con.close()
    except sqlite3.Error:
        return False


def _pending_open() -> sqlite3.Connection:
    con = store.connect("core", "")
    legacy = compat.LEGACY_PENDING_TABLE
    legacy_owner = compat.LEGACY_META_KEY
    try:
        con.execute("begin immediate")
        tables = {row[0] for row in con.execute(
            "select name from sqlite_master where type='table' and name in (?, ?)",
            ("connector_pending", legacy),
        )}
        if legacy in tables and "connector_pending" not in tables:
            con.execute(f"alter table {legacy} rename to connector_pending")
            con.execute(f"alter table connector_pending rename column {legacy_owner} to connector")
            con.execute(f"drop index if exists {legacy}_state")
            con.execute(f"drop index if exists {legacy}_created")
            tables.remove(legacy)
        for statement in PENDING_SCHEMA.strip().rstrip(";").split(";"):
            con.execute(statement)
        cols = [row[1] for row in con.execute("pragma table_info(connector_pending)")]
        for name, definition in (
            ("reported_at", "real"),
            ("started_at", "real"),
            ("origin", "text default 'chat'"),
            ("code_hash", "text"),
            ("card", "text"),
        ):
            if name not in cols:
                con.execute(f"alter table connector_pending add column {name} {definition}")
                cols.append(name)
        if legacy in tables:
            legacy_cols = {row[1] for row in con.execute(f"pragma table_info({legacy})")}
            pairs = [(name, legacy_owner if name == "connector" else name) for name in cols]
            dest, source = zip(*((name, old) for name, old in pairs if old in legacy_cols))
            # Preserve the new table's state for IDs it already knows. A legacy row whose id is already in
            # connector_pending is never discarded: when any id collides, the legacy table is kept, renamed to
            # <legacy>_unmerged, so nothing is lost (it is only read by a person, never by the code).
            collisions = con.execute(
                f"select count(*) from {legacy} where id in (select id from connector_pending)"
            ).fetchone()[0]
            con.execute(
                f"insert into connector_pending ({', '.join(dest)}) "
                f"select {', '.join(source)} from {legacy} where true order by rowid "
                "on conflict(id) do nothing"
            )
            if collisions:
                con.execute(f"drop index if exists {legacy}_state")
                con.execute(f"drop index if exists {legacy}_created")
                con.execute(f"alter table {legacy} rename to {legacy}_unmerged")
            else:
                con.execute(f"drop table {legacy}")
        con.commit()
    except BaseException:
        con.close()
        raise
    return con


def _compact_result(state: str, result_obj: object) -> dict:
    """Keep only {'ok': bool, 'code': str|None} in connector_pending.result_json (never the full tool reply)."""
    if isinstance(result_obj, dict):
        st = result_obj.get("status")
        if st in ("needs_google_permission", "needs_confirm"):
            return {"ok": False, "code": str(st)}
        ok_flag = bool(result_obj.get("ok")) if "ok" in result_obj else (state == "confirmed")
        if ok_flag:
            good = {"ok": True, "code": None}
            if _tap_note_of(result_obj) is not None:
                good["tap_note"] = _tap_note_of(result_obj)
            return good
        err = result_obj.get("error")
        code = (
            (err.get("code") if isinstance(err, dict) else None)
            or (result_obj.get("code") if isinstance(result_obj.get("code"), str) and result_obj.get("code") else None)
            or "tool_error"
        )
        out = {"ok": False, "code": str(code)}
        note = _tap_note_of(result_obj)
        if note is not None:
            out["tap_note"] = note
        return out
    return {"ok": state == "confirmed", "code": None if state == "confirmed" else "tool_error"}


TAP_NOTE_MAX = 160
CARD_TEXT_MAX = 400


def _tap_note_of(result_obj: object) -> str | None:
    """A connector's own sentence for him about how his tap ended (tap_note, max 160 characters), else None. On a failed answer it says why (T253),
    on a good one what he should know now: what a formula shows, how to use a script. Never text out of a file."""
    if not isinstance(result_obj, dict) or not isinstance(result_obj.get("ok"), bool):
        return None
    note = result_obj.get("tap_note")
    if not isinstance(note, str):
        return None
    note = note.strip()
    if not note or len(note) > TAP_NOTE_MAX:
        return None
    return note


def _prune_pending(con: sqlite3.Connection, now: float) -> None:
    """Prune only decided rows by the 7-day / 200-row cap; never delete open ('pending') or 'running' rows."""
    cutoff = now - PENDING_KEEP_DAYS * 86400
    con.execute(
        "delete from connector_pending where state in %s and created_at < ?" % _DECIDED_STATES_SQL,
        (cutoff,),
    )
    con.execute(
        "delete from connector_pending where state in %s and rowid not in "
        "(select rowid from connector_pending where state in %s order by created_at desc, rowid desc limit ?)"
        % (_DECIDED_STATES_SQL, _DECIDED_STATES_SQL),
        (PENDING_MAX_ROWS,),
    )


def _fail_stuck_running_locked(con: sqlite3.Connection, now: float) -> int:
    """Mark any row still 'running' after RUNNING_STUCK_S (120 s) as failed (interrupted) with args wiped."""
    interrupted_json = json.dumps({"ok": False, "code": "interrupted"}, sort_keys=True)
    cur = con.execute(
        "update connector_pending set state = 'failed', args_json = '{}', result_json = ?, decided_at = ? "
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
    """Mark overdue pending rows expired inside an active transaction (wiping args_json). Returns [(connector, tool, summary), ...]."""
    rows = con.execute(
        "select id, connector, tool, summary from connector_pending where state = 'pending' and expires_at <= ?",
        (now,),
    ).fetchall()
    if not rows:
        return []
    expired_json = json.dumps({"ok": False, "code": "expired"}, sort_keys=True)
    con.executemany(
        "update connector_pending set state = 'expired', args_json = '{}', result_json = ?, decided_at = ? "
        "where id = ? and state = 'pending'",
        [(expired_json, now, r[0]) for r in rows],
    )
    return [(r[1], r[2], r[3]) for r in rows]


def _log_expired_rows(expired: list[tuple[str, str, str]], now: float) -> None:
    for connector_name, tool_name, summary in expired:
        _write_tool_log(
            connector_name,
            tool_name,
            "%s (it expired)" % summary,
            None,
            extra_meta={"state": "expired"},
            now=now,
        )


def create_pending(connector_name: str, tool_name: str, args_dict: dict, summary: str, *, now=None,
                   card: str | None = None) -> str:
    """Create a pending action row in core.db connector_pending and return its 16-hex id."""
    import rivia_rules as rules
    ts = _now(now)
    pid = secrets.token_hex(8)
    args_json = json.dumps(args_dict, sort_keys=True)
    con = _pending_open()
    try:
        con.execute("begin immediate")
        try:
            dup = con.execute(
                "select id from connector_pending where state = 'pending' and expires_at > ? "
                "and connector = ? and tool = ? and args_json = ? limit 1",
                (ts, connector_name, tool_name, args_json),
            ).fetchone()
            if dup:
                con.execute("rollback")
                return dup[0]
            con.execute(
                "insert into connector_pending(id, connector, tool, args_json, summary, created_at, expires_at, state, "
                "result_json, decided_at, reported_at, started_at, origin, code_hash, card) "
                "values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (pid, connector_name, tool_name, args_json, summary, ts, ts + PENDING_TTL_S, "pending",
                 None, None, None, None, rules.current_origin(), code_hash(connector_name), card),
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
    """Open pending actions [{id, connector, label, tool, summary, created_at, expires_at}].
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
                "select id, connector, tool, summary, created_at, expires_at, card "
                "from connector_pending where state = 'pending' order by created_at asc, rowid asc"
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
            "connector": r[1],
            "label": connector_label(r[1]),
            "tool": r[2],
            # T253: the app shows `summary` on the card; a check_fn card text (may quote the file) is shown there.
            "summary": r[6] if isinstance(r[6], str) and r[6] else r[3],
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
                "select summary, state, result_json from connector_pending "
                "where state in %s and decided_at is not null and reported_at is null "
                "order by decided_at asc, rowid asc" % _DECIDED_STATES_SQL
            ).fetchall()
        finally:
            con.close()
        return [{"summary": _decided_summary(r[0], r[1], r[2]), "state": r[1]} for r in rows]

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
                "select id, summary, state, result_json from connector_pending "
                "where state in %s and decided_at is not null and reported_at is null "
                "order by decided_at asc, rowid asc" % _DECIDED_STATES_SQL
            ).fetchall()
            if rows:
                con.executemany(
                    "update connector_pending set reported_at = ? where id = ? and reported_at is null",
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
    return [{"summary": _decided_summary(r[1], r[2], r[3]), "state": r[2]} for r in rows]


# What she is told about a card that changed nothing. It stands first: the app cuts the line off after 120 characters, and "he declined '...'"
# alone made her say the card was still waiting (T261).
LAST_CARD_S = 30 * 60
_GONE = {
    "declined": "he tapped Cancel: nothing was changed and this card is gone",
    "expired": "nobody tapped in time: nothing was changed and this card is gone",
}


def _decided_summary(summary: str, state: str, result_json) -> str:
    """One decided action for turn/context: its summary, with what happened in front when it wasn't done or there's something to know."""
    for mark in TAINT_SUMMARY_PREFIXES.values():        # that note is for him, on the card
        summary = summary.removeprefix(mark)
    note = _GONE.get(state)
    if state in ("failed", "confirmed") and result_json:
        try:
            res = json.loads(result_json)
        except ValueError:
            res = None
        note = res.get("tap_note") if isinstance(res, dict) else None      # T253: one fixed sentence from the connector
    if isinstance(note, str) and note.strip():
        return "(%s) %s" % (note.strip(), summary)
    return summary


def _last_card(connector_name: str, now=None) -> str | None:
    """How his last card of this connector stands, for half an hour, in one sentence for a tool that looks something up. After "Ask him to
    tap Confirm" in the talk she went on saying that the card waits, although turn/context had told her about his Cancel (T261, T264)."""
    if not _core_has_pending_table():
        return None
    ts = _now(now)
    con = _pending_open()
    try:
        row = con.execute("select state, summary, coalesce(decided_at, created_at), expires_at from connector_pending where connector = ? "
                          "order by created_at desc, rowid desc limit 1", (connector_name,)).fetchone()
    finally:
        con.close()
    if row is None or ts - row[2] > LAST_CARD_S:
        return None
    about = row[1]
    for mark in TAINT_SUMMARY_PREFIXES.values():
        about = about.removeprefix(mark)
    if row[0] == "pending" and row[3] > ts:
        return "A card is waiting for his tap: %s" % about[:160]
    state = "expired" if row[0] == "pending" else row[0]
    return "%s, so no card is waiting. It was: %s" % (_GONE[state][0].upper() + _GONE[state][1:], about[:160]) if state in _GONE else None


# ---------- The single wrapper path for every connector tool ----------

def _missing_scopes_reply(connector_name: str, needs_scopes) -> dict | None:
    """If any per-tool needs_scopes are not granted, return the ok=True needs_google_permission reply."""
    if not needs_scopes:
        return None
    import rivia_google as google

    miss = google.missing_scopes(*needs_scopes)
    if miss:
        return compat.needs_google_permission_reply(connector_name, miss, GOOGLE_PERM_SAY)
    return None


def _run_tool_body(runner: dict, args: tuple, kwargs: dict, *, fallback_note: str | None = None, now=None):
    """Run the underlying connector tool fn, convert needs_google_permission replies, pop 'log' and write the day-log row.

    Returns (clean_reply, logged_note_or_None).
    """
    connector_name = runner["connector"]
    connector_lbl = runner["label"]
    tool_name = runner["tool"]
    remember_default = runner["remember_default"]
    fn = runner["fn"]

    miss_reply = _missing_scopes_reply(connector_name, runner.get("needs_scopes"))
    if miss_reply is not None:
        return miss_reply, None

    cv_tok = _CURRENT_CONNECTOR.set(connector_name)
    kind_tok = _CURRENT_KIND.set(runner.get("kind"))
    try:
        result = fn(*args, **kwargs)
    finally:
        _CURRENT_KIND.reset(kind_tok)
        _CURRENT_CONNECTOR.reset(cv_tok)
    if not isinstance(result, dict):
        if fallback_note:
            _write_tool_log(
                connector_name,
                tool_name,
                fallback_note,
                None,
                connector_label_str=connector_lbl,
                remember_default=remember_default,
                now=now,
            )
        return result, fallback_note

    if result.get("ok") is False and result.get("code") == "needs_google_permission":
        scopes = result.get("scopes")
        return compat.needs_google_permission_reply(connector_name, scopes, GOOGLE_PERM_SAY), None

    out = dict(result)
    is_untrusted = bool(runner.get("untrusted_output")) or (out.get("untrusted") is True)
    # An answer that says itself it holds outside text counts, also a refusal (a clash hands her the file as it is now).
    starts_taint = (
        is_untrusted
        and (out.get("ok") is True or out.get("untrusted") is True)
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
                connector_name,
                tool_name,
                note,
                details,
                connector_label_str=connector_lbl,
                remember_default=remember_default,
                extra_meta=log_extra,
                now=now,
            )
    elif fallback_note and out.get("ok") is not False:
        logged_note = fallback_note
        _write_tool_log(
            connector_name,
            tool_name,
            fallback_note,
            None,
            connector_label_str=connector_lbl,
            remember_default=remember_default,
            extra_meta=log_extra,
            now=now,
        )

    if starts_taint and not _in_practice_mode():
        record_taint(taint_source, now=now)

    return out, logged_note


def _run_check_fn(live: dict, args: tuple, kwargs: dict):
    """T253: run an acting tool's optional check_fn with kind 'reads' (GET-only network).

    Returns (outcome, args, kwargs, card):
      ("none", args, kwargs, None)      no check_fn, or it returned None: go on as before;
      ("fail", reply, None, None)       the check refused (or raised: check_failed); reply is the tool's answer;
      ("ok", new_args, new_kwargs, card) the checked arguments count from here on.
    """
    check_fn = live.get("check_fn")
    if check_fn is None:
        return "none", args, kwargs, None
    cv_tok = _CURRENT_CONNECTOR.set(live["connector"])
    kind_tok = _CURRENT_KIND.set("reads")
    try:
        try:
            bound = live["fn_sig"].bind(*args, **kwargs)
            bound.apply_defaults()
            res = check_fn(*bound.args, **bound.kwargs)
        except Exception:  # noqa: BLE001
            return "fail", {"ok": False, "code": "check_failed",
                            "error": {"code": "check_failed", "msg": "The check before the card failed."}}, None, None
    finally:
        _CURRENT_KIND.reset(kind_tok)
        _CURRENT_CONNECTOR.reset(cv_tok)
    if res is None:
        return "none", args, kwargs, None
    if not isinstance(res, dict) or not isinstance(res.get("ok"), bool):
        return "fail", {"ok": False, "code": "check_failed",
                        "error": {"code": "check_failed", "msg": "The check before the card failed."}}, None, None
    if res.get("ok") is False:
        return "fail", res, None, None
    new_args = res.get("args")
    if not isinstance(new_args, dict):
        return "fail", {"ok": False, "code": "check_failed",
                        "error": {"code": "check_failed", "msg": "The check before the card failed."}}, None, None
    try:
        rebound = live["fn_sig"].bind(**new_args)
        rebound.apply_defaults()
    except TypeError:
        return "fail", {"ok": False, "code": "check_failed",
                        "error": {"code": "check_failed", "msg": "The check before the card failed."}}, None, None
    card = res.get("card")
    if not isinstance(card, str) or not card.strip():
        card = None
    else:
        card = card.strip()[:CARD_TEXT_MAX]
    return "ok", rebound.args, rebound.kwargs, card


def _make_tool_wrapper(runner: dict):
    """Build the single loader-made sync wrapper around a connector tool fn (preserving FastMCP's schema)."""
    fn = runner["fn"]
    fn_sig = runner["fn_sig"]
    kind = runner["kind"]
    connector_name = runner["connector"]
    tool_name = runner["tool"]
    fallback_summary = runner["summary"]

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        live = _TOOL_RUNNERS.get(tool_name) or runner
        in_practice = _in_practice_mode()
        if gate.is_blocked(tool_name, can_ask=(kind == "acts" and not in_practice)):
            # T159: Jordan blocked this tool (reads too), or the gate's settings can't be read. Nothing is written.
            gate.log_decision(tool_name, "blocked", gate.BLOCKED_SAY)
            return gate.blocked_reply()
        if not in_practice:
            unmet = unmet_reply(connector_name)
            if unmet is not None:
                return unmet
        if kind == "acts" and not in_practice and not is_tool_unlocked(connector_name, tool_name):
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
                cv_tok = _CURRENT_CONNECTOR.set(connector_name)
                kind_tok = _CURRENT_KIND.set("reads")
                try:
                    would_do = str(summary_fn(*bound.args, **bound.kwargs) or "").strip()
                finally:
                    _CURRENT_KIND.reset(kind_tok)
                    _CURRENT_CONNECTOR.reset(cv_tok)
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
            if not is_tool_unlocked(connector_name, tool_name):
                # Locked in real use: say so, so the practice log shows it would be refused for real.
                reply["locked"] = True
            return reply
        miss_reply = _missing_scopes_reply(connector_name, live.get("needs_scopes"))
        if miss_reply is not None:
            return miss_reply
        taint_state = taint.since(now=_taint_now()) if kind == "acts" else None
        decision = None
        if kind == "acts":
            try:
                import rivia_rules as _rules_mod
                origin_now = _rules_mod.current_origin()
            except Exception:  # noqa: BLE001
                origin_now = "goal"   # can't tell where the call came from: treat it as the strictest origin
            decision = gate.decide(tool_name, live.get("action_kind"), rule_args, {
                "acts": True, "mode": _tool_mode(tool_name), "tainted": bool(taint_state),
                "paused": bool(agent_pause.is_paused()), "origin": origin_now, "rule_ask": needs_confirm_rule})
        card_text = None
        checked = False
        if kind == "acts" and live.get("check_fn") is not None and decision["do"] != "blocked":
            # T253: the pre-card check runs after the switch, lock and gate checks, before summary_fn.
            if decision["do"] != "run":
                live["fn_sig"].bind(*args, **kwargs)   # bad arguments still raise here, as before
            outcome, c_args, c_kwargs, c_card = _run_check_fn(live, args, kwargs)
            if outcome == "fail":
                if isinstance(c_args, dict) and c_args.get("untrusted") is True and not _in_practice_mode():
                    record_taint(_taint_source_for(live, c_args))
                return c_args
            if outcome == "ok":
                args, kwargs, card_text, checked = c_args, c_kwargs, c_card, True
                try:
                    rebound_rules = live["fn_sig"].bind(*args, **kwargs)
                    rebound_rules.apply_defaults()
                    rule_args = dict(rebound_rules.arguments)
                except TypeError:
                    pass
        if kind == "acts" and decision["do"] != "run":
            if decision["do"] == "blocked":
                gate.log_decision(tool_name, "blocked", decision["why"])
                return gate.blocked_reply()
            bound = live["fn_sig"].bind(*args, **kwargs)   # bad arguments still raise here, as before the gate
            bound.apply_defaults()
            try:
                summary_fn = live["summary_fn"]
                cv_tok = _CURRENT_CONNECTOR.set(connector_name)
                kind_tok = _CURRENT_KIND.set("reads")
                try:
                    summary_text = str(summary_fn(*bound.args, **bound.kwargs) or "").strip()
                finally:
                    _CURRENT_KIND.reset(kind_tok)
                    _CURRENT_CONNECTOR.reset(cv_tok)
            except Exception:  # noqa: BLE001
                gate.log_decision(tool_name, "refused", "the summary could not be built")
                return {"ok": False, "code": "summary_failed",
                        "error": {"code": "summary_failed", "msg": "Could not build confirmation summary."}}
            if not summary_text:
                summary_text = live.get("summary") or fallback_summary or tool_name
            if decision["do"] == "hand_off":
                gate.log_decision(tool_name, "hand_off", decision["why"])
                return gate.hand_off_reply(summary_text)
            reason_note = None
            if decision["do"] == "review":
                verdict = gate.review(tool_name, live.get("action_kind"), rule_args, summary_text)
                if verdict["run"]:
                    gate.log_decision(tool_name, "ran_after_check", verdict["why"])
                    reply, _note = _run_tool_body(live, args, kwargs)
                    if isinstance(reply, dict) and reply.get("ok") is not False:
                        reply["second_check"] = "A second check said low risk (%s). Tell Jordan what you did." % verdict["why"]
                    return reply
                reason_note = verdict["why"]
                gate.log_decision(tool_name, "asked_after_check", reason_note)
            else:
                gate.log_decision(tool_name, "asked", decision["why"])
            taint_prefix = ""
            if taint_state and not summary_text.startswith(tuple(TAINT_SUMMARY_PREFIXES.values())):
                prefix = TAINT_SUMMARY_PREFIXES.get(
                    taint_state["source"], TAINT_SUMMARY_PREFIXES[taint.DEFAULT_SOURCE]
                )
                taint_prefix = prefix
                summary_text = prefix + summary_text
            if reason_note:
                summary_text = "%s (second check: %s)" % (summary_text, reason_note)
            try:
                args_dict = dict(bound.arguments)
                if live.get("check_fn") is None:
                    pid = create_pending(connector_name, tool_name, args_dict, summary_text)
                else:
                    card_store = None
                    if card_text:
                        card_store = (taint_prefix + card_text)[:CARD_TEXT_MAX] if taint_prefix else card_text
                        if reason_note:
                            card_store = "%s (second check: %s)" % (card_store, reason_note)
                            card_store = card_store[:CARD_TEXT_MAX]
                    pid = create_pending(connector_name, tool_name, args_dict, summary_text, card=card_store)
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
        if kind == "reads" and not in_practice and isinstance(reply, dict) and reply.get("status") != "needs_google_permission":
            card = _last_card(connector_name)
            if card:
                reply["last_card"] = card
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
                "select connector, tool, args_json, summary, expires_at, state, origin, code_hash from connector_pending "
                "where id = ?",
                (pid,),
            ).fetchone()
            if row is None:
                if n_stuck:
                    _prune_pending(con, ts)
                    con.execute("commit")
                else:
                    con.execute("rollback")
                return 404, {"ok": False, "code": "not_found", "error": "no such pending action"}
            connector_name, tool_name, args_json, summary, expires_at, state, origin, card_hash = row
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
                    "update connector_pending set state = 'expired', args_json = '{}', result_json = ?, decided_at = ? "
                    "where id = ? and state = 'pending'",
                    (expired_json, ts, pid),
                )
                _prune_pending(con, ts)
                con.execute("commit")
                expired_now = True
            elif decision == "decline":
                declined_json = json.dumps({"ok": False, "code": "declined"}, sort_keys=True)
                con.execute(
                    "update connector_pending set state = 'declined', args_json = '{}', result_json = ?, decided_at = ? "
                    "where id = ? and state = 'pending'",
                    (declined_json, ts, pid),
                )
                _prune_pending(con, ts)
                con.execute("commit")
                expired_now = False
            else:
                # Claim the row atomically before running the tool outside the write lock.
                claimed = con.execute(
                    "update connector_pending set state = 'running', started_at = ? where id = ? and state = 'pending'",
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
        _write_tool_log(connector_name, tool_name, "%s (it expired)" % summary, None,
                        extra_meta={"state": "expired"}, now=ts)
        return 409, {"ok": False, "code": "expired", "error": "action has expired"}

    if decision == "decline":
        _write_tool_log(connector_name, tool_name, "%s (he declined)" % summary, None,
                        extra_meta={"state": "declined"}, now=ts)
        return 200, {"ok": True, "state": "declined", "result_summary": "Declined: %s" % summary}

    # Confirm path: verify connector & tool are loaded and switched on, then run through the wrapper path minus mode check.
    finalized = False
    try:
        runner = _TOOL_RUNNERS.get(tool_name)
        if runner is None or runner.get("connector") != connector_name or not toggles.runs("connector.%s" % connector_name):
            fail_res = {"ok": False, "code": "switched_off"}
            _finalize_pending(pid, "failed", fail_res, ts)
            finalized = True
            return 409, {"ok": False, "code": "switched_off", "error": "connector is switched off or not loaded"}
        if card_hash is None or card_hash != code_hash(connector_name):
            # The card remembers the code it was made for (T155 round 3). New code gets a new card.
            _finalize_pending(pid, "failed", {"ok": False, "code": "changed"}, ts)
            finalized = True
            return 409, {"ok": False, "code": "changed", "error": "This changed since I asked. Ask me again."}
        tap = gate.tap_check(tool_name, runner.get("action_kind"))   # the stricter of card time and tap time wins
        if tap is not None:
            _finalize_pending(pid, "failed", {"ok": False, "code": tap["code"]}, ts)
            finalized = True
            gate.log_decision(tool_name, "refused_at_tap", tap["code"])
            return 409, {"ok": False, "code": tap["code"], "error": tap["error"]}
        unmet = unmet_reply(connector_name)
        if unmet is not None:
            _finalize_pending(pid, "failed", {"ok": False, "code": "needs"}, ts)
            finalized = True
            return 409, {"ok": False, "code": "needs", "error": unmet["say"]}
        if runner.get("kind") == "acts" and not is_tool_unlocked(connector_name, tool_name):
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
        else:
            from rivia_plugins import own_names_in_use

            if own_names_in_use():
                import rivia_rules as rules

                current_rules = rules.evaluate([{"tool": tool_name, "args": stored_args}], origin=origin,
                                               already_counted=True, now=ts)
                if not current_rules["allowed"]:
                    hit = current_rules["blocked"][0]
                    _finalize_pending(pid, "failed", {"ok": False, "code": "rule_blocked"}, ts)
                    finalized = True
                    return 409, {"ok": False, "code": "rule_blocked", "error": hit["rule"] or hit["why"]}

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
            tap_note = _tap_note_of(res)
            if tap_note is not None:
                result_summary = tap_note
        else:
            final_state = "confirmed"
            result_summary = holder["note"] or summary
            tap_note = _tap_note_of(res)
            if tap_note is not None:
                result_summary = "%s. %s" % (result_summary.rstrip(". "), tap_note)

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
                "update connector_pending set state = ?, args_json = '{}', result_json = ?, decided_at = ? where id = ?",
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
    connector_name = folder_name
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
        connector_name = manifest["name"]
        label = manifest["label"]
        version = manifest["version"]
        description = manifest["description"]

        # AST import and tripwire check BEFORE executing any module code.
        check_connector_imports(folder)

        mod_path = os.path.join(folder, manifest["module"])
        mod_name = "rivia_connector_%s" % connector_name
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
            cfn = None
            if t.get("check_fn"):
                cfn_name = t["check_fn"]
                cfn = getattr(mod, cfn_name, None)
                if not callable(cfn):
                    raise ValueError("module %r has no callable check_fn %r" % (manifest["module"], cfn_name))
                try:
                    _validate_summary_fn(t["name"], cfn_name, fn_sig, cfn)
                except ValueError as e:
                    raise ValueError("check_fn %r for acting tool %r is invalid: %s" % (cfn_name, t["name"], e)) from e
            runner = {
                "connector": connector_name,
                "label": label,
                "tool": t["name"],
                "kind": t["kind"],
                "summary": t["summary"],
                "remember_default": manifest["remember_default"],
                "fn": fn,
                "fn_sig": fn_sig,
                "summary_fn": sfn,
                "check_fn": cfn,
                "needs_scopes": list(t.get("needs_scopes") or ()),
                "untrusted_output": bool(t.get("untrusted_output", False)),
                "action_kind": t.get("action_kind") or "other",
            }
            wrapped = _make_tool_wrapper(runner)
            resolved.append((t, wrapped, runner))

        _dry_run_fastmcp([(t, wrapped) for t, wrapped, _r in resolved])

        _CONNECTOR_FOLDERS[connector_name] = folder
        toggles.add_connector_switch(connector_name, manifest["switch_title"])
        switch_id = "connector.%s" % connector_name
        source_tag = "connector:%s" % connector_name
        tool_names: list[str] = []
        for t, wrapped, runner in resolved:
            gate = functools.partial(is_tool_unlocked, connector_name, t["name"]) if t["kind"] == "acts" else None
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
            "name": connector_name,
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
        _cleanup_connector(connector_name)
        if folder_name != connector_name:
            _cleanup_connector(folder_name)
        print(
            "rivia: connector %s did not load (%s); everything else keeps running." % (folder_name, type(e).__name__),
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


def _skill_and_routine_owners(valid_connectors: set[str]) -> tuple[dict[str, str], dict[str, str]]:
    """Read-only lookup of skill -> connector and routine -> connector ownership on disk for cycle detection."""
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
                    present, conn, _err = compat.read_owner_field(raw)
                    sname = raw.get("name") or entry
                    if present and isinstance(sname, str) and isinstance(conn, str) and conn in valid_connectors:
                        skill_owners[sname] = conn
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
                    present, conn, _err = compat.read_owner_field(raw)
                    if isinstance(rname, str):
                        if present and isinstance(conn, str) and conn in valid_connectors:
                            routine_owners[rname] = conn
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
    """Pre-validate manifests to detect dependency cycles before executing any connector code.
    Returns {folder_name: failed_record} for every connector involved in a cycle."""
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
        cname = manifest["name"]
        valid[cname] = manifest
        for t in manifest["tools"]:
            tool_owners[t["name"]] = cname

    if not valid:
        return {}

    valid_set = set(valid)
    skill_owners, routine_owners = _skill_and_routine_owners(valid_set)

    graph: dict[str, list[str]] = {}
    for cname, manifest in valid.items():
        edges: list[str] = []
        for dep in manifest["depends"]:
            dkind, dname = next(iter(dep.items()))
            dkind = compat.normalize_depend_kind(dkind)
            target = None
            if dkind == "connector":
                target = dname
            elif dkind == "tool":
                target = tool_owners.get(dname)
            elif dkind == "skill":
                target = skill_owners.get(dname)
            elif dkind == "routine":
                target = routine_owners.get(dname)
            if target in valid_set and target not in edges:
                edges.append(target)
        graph[cname] = edges

    cycle_errors: dict[str, dict] = {}
    for cname in sorted(valid):
        cycle = _find_cycle_from(cname, graph)
        if cycle is not None:
            m = valid[cname]
            cycle_errors[cname] = {
                "name": cname,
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
    """Reload the skillbook alongside connectors load/reload. Never raises."""
    try:
        import rivia_skillbook as skillbook
        skillbook.load_skills()
    except Exception as e:  # noqa: BLE001
        print(
            "rivia: skillbook did not load (%s); everything else keeps running." % type(e).__name__,
            file=sys.stderr,
        )


def _reload_routines() -> None:
    """Reload routines alongside connectors and skillbook load/reload. Never raises."""
    try:
        import rivia_routines as routines
        routines.load_routines()
    except Exception as e:  # noqa: BLE001
        print(
            "rivia: routines did not load (%s); everything else keeps running." % type(e).__name__,
            file=sys.stderr,
        )


def _reload_plugins() -> None:
    """Load plugins AFTER connectors, skillbook and routines (it checks the names they define). Never raises."""
    try:
        import rivia_plugins
        rivia_plugins.load_plugins()
    except Exception as e:  # noqa: BLE001
        print("rivia: plugins did not load (%s); everything else keeps running." % type(e).__name__, file=sys.stderr)


def load_all() -> list[dict]:
    """Discover, validate and load every connector under connectors_dir(). Never raises."""
    _cleanup_all_connectors()
    try:
        _recover_stuck_pending()
    except Exception:  # noqa: BLE001
        pass
    reloaded_extras = False
    try:
        if not connectors_enabled():
            return []
        root = connectors_dir()
        if not os.path.isdir(root):
            return []
        try:
            entries = sorted(os.listdir(root))
        except OSError as e:
            print(
                "rivia: connectors folder could not be read (%s); everything else keeps running." % type(e).__name__,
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
                _CONNECTORS.append(rec)
                print(
                    "rivia: connector %s did not load (%s); everything else keeps running." % (entry, rec["error"]),
                    file=sys.stderr,
                )
            else:
                _CONNECTORS.append(_load_one(entry, folder))

        _reload_skillbook()
        _reload_routines()
        _reload_plugins()
        reloaded_extras = True
        return loaded()
    finally:
        if not reloaded_extras:
            _reload_skillbook()
            _reload_routines()
            _reload_plugins()


def loaded() -> list[dict]:
    """Summary of each discovered connector for the Server Hub: live switch state, dependencies and data size."""
    import rivia_toggles as toggles

    out: list[dict] = []
    for rec in _CONNECTORS:
        name = rec["name"]
        ok_flag = bool(rec["ok"])
        sw_on = bool(toggles.runs("connector.%s" % name)) if ok_flag else False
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
            "data_bytes": _connector_data_bytes(name),
            "depends": dep_list,
            "depends_met": dep_met,
            "missing": dep_missing,
        })
    return out


# ---------- Phone Connectors screen payload (D) ----------

def screen_view(*, now=None) -> dict:
    """Data for GET /phone/v1/screens/connectors. No message text, no args, no tokens."""
    import rivia_connector_settings as connector_settings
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
    for rec in _CONNECTORS:
        name = rec["name"]
        ok_flag = bool(rec["ok"])
        switch_id = "connector.%s" % name
        if ok_flag and switch_id in toggles.BY_ID:
            try:
                sw_state = toggles.states(only=switch_id)[switch_id][0]
            except Exception:  # noqa: BLE001
                sw_state = "off"
        else:
            sw_state = "off"
        needs = [s for s in rec.get("google_scopes") or () if google.scope_wanted(s)]
        missing = [s for s in needs if s not in granted]
        dep_list = [dict(d) for d in (rec.get("depends") or ())]
        dep_met, dep_missing = depends_status(name)
        unlocked_set = set(connector_settings.get_unlocked(name)) if ok_flag else set()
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
        "connectors": items,
        "pending_count": pending_count(now=now),
    }
