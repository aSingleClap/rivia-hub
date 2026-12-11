# rivia_apps.py (core): plug-and-play app discovery, validation, import guard and loader.
#
# Each app lives in tablet/apps/<name>/ (or $RIVIA_APPS_DIR/<name>/) with a manifest.json and its own
# Python module. load_all() runs from rivia_server.build_doors() before rivia_registry.install_on():
#   1. Validates manifest.json (strict keys, app name, module path, tool names, budgets, kinds).
#   2. Parses every .py in the app folder with ast and refuses any disallowed import BEFORE executing.
#   3. Loads the module via importlib.util.spec_from_file_location under "rivia_app_<name>" (never sys.path).
#   4. Registers the app's off-by-default switch ("app.<name>", layer 10) and each tool in rivia_registry.
#
# Isolation rule: any broken app is skipped, cleaned up, logged once to stderr, and reported in loaded()
# for the Server Hub. Nothing an app does can stop the server.
import ast
import importlib.util
import inspect
import json
import os
import re
import sys

import rivia_paths

APP_NAME_RE = re.compile(r"^[a-z0-9_]{2,24}$")
TOOL_NAME_RE = re.compile(r"^[a-z0-9_]{3,64}$")
REMEMBER_DEFAULTS = ("details", "note", "none")
MIN_BUDGET_S = 1
MAX_BUDGET_S = 25

# Review tripwire for apps that arrive through reviewed PRs, not a security sandbox.
_TRIPWIRE_CALLS = frozenset({"__import__", "exec", "eval", "compile"})
_TRIPWIRE_LITERALS = (".rivia", "today.db", "dream_archive", "token", "backup-state")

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
TOOL_KEYS = frozenset({
    "name",
    "fn",
    "kind",
    "time_budget_s",
    "description",
    "summary",
})

# Cached per-app load results from the most recent load_all() run.
_APPS: list[dict] = []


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
    unknown = sorted(keys - MANIFEST_KEYS)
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
        tunknown = sorted(tkeys - TOOL_KEYS)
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

        norm_tools.append({
            "name": tname,
            "fn": fn_name,
            "kind": kind,
            "time_budget_s": budget,
            "description": desc.strip(),
            "summary": summary.strip(),
        })

    return {
        "name": name,
        "label": manifest["label"].strip(),
        "version": manifest["version"].strip(),
        "description": manifest["description"].strip(),
        "switch_title": manifest["switch_title"].strip(),
        "module": module,
        "remember_default": remember,
        "google_scopes": list(scopes),
        "tools": norm_tools,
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
    """Remove any registry tools, layer-10 switch, and loaded sys.modules entry for one app."""
    import rivia_registry as registry
    import rivia_toggles as toggles

    source_tag = "app:%s" % name
    registry.REGISTRY[:] = [e for e in registry.REGISTRY if e.source != source_tag]
    toggles.remove_app_switch(name)
    sys.modules.pop("rivia_app_%s" % name, None)


def _cleanup_all_apps() -> None:
    """Remove all previously loaded app tools, switches and modules before a fresh load_all()."""
    import rivia_registry as registry
    import rivia_toggles as toggles

    registry.REGISTRY[:] = [e for e in registry.REGISTRY if not e.source.startswith("app:")]
    app_ids = [p["id"] for p in toggles.P if p["layer"] == 10 and p["id"].startswith("app.")]
    for pid in app_ids:
        toggles.remove_app_switch(pid[len("app."):])
    for mod_name in [m for m in list(sys.modules) if m.startswith("rivia_app_")]:
        sys.modules.pop(mod_name, None)
    _APPS.clear()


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
    _APPS[:] = [{
        "name": "*",
        "label": "Apps loader",
        "version": None,
        "ok": False,
        "error": _short_error(exc),
        "tools": [],
    }]


def _validate_tool_fn(tname: str, fn: object) -> None:
    """Part 1 supports plain sync tool functions without *args or **kwargs."""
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


def _dry_run_fastmcp(resolved: list[tuple[dict, object]]) -> None:
    """Dry-run registration on a throwaway FastMCP instance so any registration error refuses the app here."""
    if not resolved:
        return
    from fastmcp import FastMCP

    dry = FastMCP("rivia-app-dryrun")
    for t, fn in resolved:
        dry.tool(name=t["name"], description=t["description"])(fn)


def _load_one(folder_name: str, folder: str) -> dict:
    import rivia_registry as registry
    import rivia_toggles as toggles

    label = folder_name
    version = None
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

        manifest = validate_manifest(raw, folder, folder_name=folder_name)
        app_name = manifest["name"]
        label = manifest["label"]
        version = manifest["version"]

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

        # Resolve, signature-check, and dry-run every declared tool before registering anything.
        existing_names = {e.name for e in registry.REGISTRY}
        resolved: list[tuple[dict, object]] = []
        for t in manifest["tools"]:
            if t["name"] in existing_names:
                raise ValueError("tool name %r collides with an existing tool" % t["name"])
            fn = getattr(mod, t["fn"], None)
            if not callable(fn):
                raise ValueError("module %r has no callable %r" % (manifest["module"], t["fn"]))
            _validate_tool_fn(t["name"], fn)
            resolved.append((t, fn))

        _dry_run_fastmcp(resolved)

        toggles.add_app_switch(app_name, manifest["switch_title"])
        switch_id = "app.%s" % app_name
        source_tag = "app:%s" % app_name
        tool_names: list[str] = []
        for t, fn in resolved:
            registry.register(registry.ToolEntry(
                name=t["name"],
                description=t["description"],
                label=label,
                switch=switch_id,
                kind=t["kind"],
                time_budget_s=t["time_budget_s"],
                fn=fn,
                summary=t["summary"],
                source=source_tag,
            ))
            tool_names.append(t["name"])

        return {
            "name": app_name,
            "label": label,
            "version": version,
            "ok": True,
            "error": None,
            "tools": tool_names,
            "google_scopes": list(manifest["google_scopes"]),
            "remember_default": manifest["remember_default"],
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
            "ok": False,
            "error": _short_error(e),
            "tools": [],
        }


def load_all() -> list[dict]:
    """Discover, validate and load every app under apps_dir(). Never raises."""
    _cleanup_all_apps()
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
    for entry in entries:
        if entry.startswith(".") or entry == "__pycache__":
            continue
        folder = os.path.join(root, entry)
        if not os.path.isdir(folder) or os.path.islink(folder):
            continue
        if not os.path.isfile(os.path.join(folder, "manifest.json")):
            continue
        _APPS.append(_load_one(entry, folder))
    return loaded()


def loaded() -> list[dict]:
    """Summary of each discovered app for the Server Hub: live switch state and data size."""
    import rivia_toggles as toggles

    out: list[dict] = []
    for rec in _APPS:
        name = rec["name"]
        ok_flag = bool(rec["ok"])
        sw_on = bool(toggles.runs("app.%s" % name)) if ok_flag else False
        out.append({
            "name": name,
            "label": rec["label"],
            "version": rec["version"],
            "ok": ok_flag,
            "error": rec["error"],
            "switch": sw_on,
            "tools": list(rec["tools"]),
            "data_bytes": _app_data_bytes(name),
        })
    return out
