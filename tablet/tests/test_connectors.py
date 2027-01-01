"""Connectors, part 1 (tablet): plug-and-play connector system end to end.
Tests manifest validation, AST import guard, kit mood-safety boundary, loader isolation,
live per-connector switch filtering, per-connector private DB storage (700/600), reset-trap survival,
RIVIA_CONNECTORS master off, Hub status parts.connectors, automatic discovery of connectors/<name>/tests/test_*.py,
and zero leftover connector-sense 'plugin' occurrences in tablet/.

Throwaway RIVIA_DIR and secrets; never touches ~/rivia, ~/.rivia or live code.
    python test_connectors.py
"""
import ast
import asyncio
import copy
import json
import os
import re
import secrets
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
import types
import urllib.request

import _paths  # tests/_paths.py: the one place tests learn where the code is
_paths.add_code_to_path()

TMP = tempfile.mkdtemp()
DOT = os.path.join(TMP, "dot")
os.makedirs(DOT, mode=0o700)
RIVIA_DIR = os.path.join(TMP, "rivia")
os.makedirs(os.path.join(RIVIA_DIR, "logs"), exist_ok=True)
os.makedirs(os.path.join(RIVIA_DIR, "state"), exist_ok=True)
FIXTURE_CONNECTORS = str(_paths.FIXTURES / "connectors")

os.environ.update(
    RIVIA_DIR=RIVIA_DIR,
    RIVIA_HOME=RIVIA_DIR,
    RIVIA_DOTDIR=DOT,
    RIVIA_DB=os.path.join(TMP, "auth.db"),
    RIVIA_ADMIN_TOKEN_PATH=os.path.join(DOT, "admin.token"),
    HOME=TMP,
    RIVIA_ISSUER="https://mcp.rivia.observer",
    RIVIA_JWT_KEY=secrets.token_hex(32),
    RIVIA_SIGNIN_CHECK="0",
    RIVIA_BODY_COLLECTOR="0",
    RIVIA_DREAM="0",
    RIVIA_GOOGLE_TOKEN_PATH=os.path.join(DOT, "google_token.json"),
    RIVIA_CONNECTORS_DIR=FIXTURE_CONNECTORS,
)
for _k in ("RIVIA_CONNECTORS", "RIVIA_APPS", "RIVIA_APPS_DIR", "RIVIA_TEST_SNEAKY_RAN"):
    os.environ.pop(_k, None)

import uvicorn  # noqa: E402
from fastmcp import Client  # noqa: E402

import rivia_appkit as appkit  # noqa: E402
import rivia_connectors as connectors  # noqa: E402
import rivia_auth as ra  # noqa: E402
import rivia_paths  # noqa: E402
import rivia_phone_paths as phone_paths  # noqa: E402
import rivia_registry as reg  # noqa: E402
import rivia_server as rs  # noqa: E402
import rivia_time as rtime  # noqa: E402
import rivia_toggles as toggles  # noqa: E402
import rivia_tools as tools  # noqa: E402

FAILED = 0
CHECKS = 0
FAIL_LABELS = []


def ok(cond, label):
    global FAILED, CHECKS
    CHECKS += 1
    if cond:
        print("  ok ·", label)
    else:
        print("FAIL ·", label)
        FAIL_LABELS.append(label)
        FAILED += 1


def expect_value_error(fn, label, substr=None):
    try:
        fn()
    except ValueError as e:
        if substr is None or substr.lower() in str(e).lower():
            ok(True, "%s (%s)" % (label, str(e)))
        else:
            ok(False, "%s (expected %r in %r)" % (label, substr, str(e)))
        return
    ok(False, "%s (did not raise ValueError)" % label)


# =============================================================================
print("1. Kit mood-safety, helpers and google_request boundary")
# =============================================================================
kit_src = open(_paths.src("rivia_appkit.py"), encoding="utf-8").read()
for banned in ("rivia_emotion", "nudge", "set_switch", "set_mode", "rivia_memory"):
    ok(banned not in kit_src, "rivia_appkit.py source contains no %r" % banned)

# Item 3: kit module namespace must expose NO module from core/doors/body/mind/memory (or any module at all).
rivia_folder_prefixes = tuple(os.path.abspath(os.path.join(str(_paths.CODE), d)) + os.sep for d in rivia_paths.FOLDERS)
leaked_rivia_mods = []
leaked_any_mods = []
for attr_name, attr_val in vars(appkit).items():
    if isinstance(attr_val, types.ModuleType):
        leaked_any_mods.append(attr_name)
        mfile = os.path.abspath(getattr(attr_val, "__file__", "") or "")
        if mfile.startswith(rivia_folder_prefixes):
            leaked_rivia_mods.append(attr_name)
ok(not leaked_rivia_mods, "rivia_appkit namespace has no module from core/doors/body/mind/memory: %s" % leaked_rivia_mods)
ok(not leaked_any_mods and not hasattr(appkit, "_toggles") and not hasattr(appkit, "set_switch"),
   "rivia_appkit binds only specific functions, never whole modules: %s" % leaked_any_mods)
ok(not hasattr(appkit, "google_token") and callable(getattr(appkit, "google_request", None)),
   "rivia_appkit exposes google_request and never google_token")
ok(not hasattr(appkit, "maps_key") and callable(getattr(appkit, "maps_request", None)),
   "rivia_appkit exposes maps_request and never maps_key")
expect_value_error(
    lambda: appkit.maps_request("maps", "routes", "POST", "https://evil.example/v2", field_mask="routes.duration"),
    "appkit.maps_request rejects disallowed host",
    "host",
)
expect_value_error(
    lambda: appkit.maps_request("maps", "routes", "POST", "https://routes.googleapis.com/directions/v2:computeRoutes", field_mask="*"),
    "appkit.maps_request rejects wildcard field_mask",
    "wildcard",
)
st_mk, rep_mk = appkit.maps_request("maps", "geocode", "GET", "https://geocode.googleapis.com/v4beta/geocode/address", params={"addressQuery": "Boston"})
ok(st_mk == 0 and rep_mk == {"error": "no_key"},
   "appkit.maps_request returns (0, {'error': 'no_key'}) when maps.key is missing: %s" % (rep_mk,))

ok(appkit.ok(greeting="hi") == {"ok": True, "greeting": "hi"}, "appkit.ok builds flat ok=True dict")
fail_rep = appkit.fail("bad_input", "missing date")
ok(fail_rep["ok"] is False and fail_rep["code"] == "bad_input"
   and fail_rep["error"] == {"code": "bad_input", "msg": "missing date"},
   "appkit.fail builds ok=False dict with code and error details: %s" % fail_rep)
now_dt = appkit.now()
ok(now_dt.tzinfo == rtime.TZ and len(appkit.today()) == 10 and appkit.today().count("-") == 2,
   "appkit.now() and appkit.today() return New York time via rivia_time")

st_bad_gr, rep_bad_gr = appkit.google_request("../bad", "GET", "https://www.googleapis.com/x", scopes=["s"])
ok(st_bad_gr == 0 and isinstance(rep_bad_gr, dict) and rep_bad_gr.get("code") == "bad_connector",
   "appkit.google_request validates connector name without raising: %s" % rep_bad_gr)

expect_value_error(lambda: appkit.connector_dir("../escape"), "appkit.connector_dir rejects path traversal")
expect_value_error(lambda: appkit.open_db("hello", "../escape.db"), "appkit.open_db rejects path traversal filename")
expect_value_error(lambda: appkit.open_db("hello", "google_token.db"), "appkit.open_db rejects token-named DB")


# =============================================================================
print("2. Manifest validation rules")
# =============================================================================
hello_dir = os.path.join(FIXTURE_CONNECTORS, "hello")
valid_manifest = json.load(open(os.path.join(hello_dir, "manifest.json"), encoding="utf-8"))
norm = connectors.validate_manifest(valid_manifest, hello_dir)
ok(norm["name"] == "hello" and len(norm["tools"]) == 4
   and norm["google_scopes"] == ["https://www.googleapis.com/auth/hello.fake"],
   "validate_manifest accepts valid hello manifest")

m_nosum = copy.deepcopy(valid_manifest)
del m_nosum["tools"][1]["summary_fn"]
expect_value_error(lambda: connectors.validate_manifest(m_nosum, hello_dir),
                   "rejects acting tool without summary_fn", "summary_fn")

m_drive = copy.deepcopy(valid_manifest)
m_drive["google_scopes"] = ["https://www.googleapis.com/auth/drive.file"]
expect_value_error(lambda: connectors.validate_manifest(m_drive, hello_dir),
                   "rejects /auth/drive scope in connector manifest", "drive")

m_scopes = copy.deepcopy(valid_manifest)
m_scopes["google_scopes"] = ["https://www.googleapis.com/auth/calendar.events.readonly"]
m_scopes["remember_default"] = "details"
ok(connectors.validate_manifest(m_scopes, hello_dir)["google_scopes"] == m_scopes["google_scopes"],
   "validate_manifest accepts and preserves google_scopes list of strings")

m_missing = copy.deepcopy(valid_manifest)
del m_missing["description"]
expect_value_error(lambda: connectors.validate_manifest(m_missing, hello_dir), "rejects missing key", "missing")

m_unknown = copy.deepcopy(valid_manifest)
m_unknown["extra"] = 1
expect_value_error(lambda: connectors.validate_manifest(m_unknown, hello_dir), "rejects unknown key", "unknown")

m_badname = copy.deepcopy(valid_manifest)
m_badname["name"] = "Bad-Name"
expect_value_error(lambda: connectors.validate_manifest(m_badname, hello_dir, folder_name="Bad-Name"),
                   "rejects invalid connector name", "bad connector name")

m_mismatch = copy.deepcopy(valid_manifest)
expect_value_error(lambda: connectors.validate_manifest(m_mismatch, hello_dir, folder_name="other"),
                   "rejects name != folder name", "does not match")

m_escape = copy.deepcopy(valid_manifest)
m_escape["module"] = "../sneaky/sneaky_connector.py"
expect_value_error(lambda: connectors.validate_manifest(m_escape, hello_dir),
                   "rejects module escaping connector folder", "inside the connector folder")

m_nonpy = copy.deepcopy(valid_manifest)
m_nonpy["module"] = "manifest.json"
expect_value_error(lambda: connectors.validate_manifest(m_nonpy, hello_dir),
                   "rejects non-.py module", ".py")

m_prefix = copy.deepcopy(valid_manifest)
m_prefix["tools"][0]["name"] = "other_greet"
expect_value_error(lambda: connectors.validate_manifest(m_prefix, hello_dir),
                   "rejects tool name without '<connector>_' prefix", "hello_")

m_forbid = copy.deepcopy(valid_manifest)
m_forbid["tools"][0]["name"] = "status"
expect_value_error(lambda: connectors.validate_manifest(m_forbid, hello_dir),
                   "rejects rivia_registry forbidden name", "forbidden")

m_phone = copy.deepcopy(valid_manifest)
m_phone["tools"][0]["name"] = "hello_phone_check"
expect_value_error(lambda: connectors.validate_manifest(m_phone, hello_dir),
                   "rejects tool name containing 'phone'", "phone")

# Verify reuse of rivia_phone_paths segments (e.g. 'emotion', 'ping', 'toggles')
derived_segs = connectors._phone_segments()
ok({"emotion", "ping", "toggles", "memory", "reading"} <= derived_segs
   and any(p.startswith(phone_paths.PREFIX) for p in phone_paths.PATHS),
   "phone segments are derived from rivia_phone_paths.PATHS")
m_seg = copy.deepcopy(valid_manifest)
m_seg["tools"][0]["name"] = "hello_toggles_read"
expect_value_error(lambda: connectors.validate_manifest(m_seg, hello_dir),
                   "rejects tool name containing a /phone/v1/ segment", "toggles")

m_dup = copy.deepcopy(valid_manifest)
m_dup["tools"][1]["name"] = "hello_greet"
expect_value_error(lambda: connectors.validate_manifest(m_dup, hello_dir), "rejects duplicate tool names", "duplicate")

for bad_budget in (0, 26, -1, True):
    m_b = copy.deepcopy(valid_manifest)
    m_b["tools"][0]["time_budget_s"] = bad_budget
    expect_value_error(lambda m_=m_b: connectors.validate_manifest(m_, hello_dir),
                       "rejects time_budget_s=%r" % (bad_budget,), "time_budget_s")

m_kind = copy.deepcopy(valid_manifest)
m_kind["tools"][0]["kind"] = "writes"
expect_value_error(lambda: connectors.validate_manifest(m_kind, hello_dir), "rejects invalid kind", "kind")

m_rem = copy.deepcopy(valid_manifest)
m_rem["remember_default"] = "always"
expect_value_error(lambda: connectors.validate_manifest(m_rem, hello_dir), "rejects invalid remember_default", "remember_default")

m_badscopes = copy.deepcopy(valid_manifest)
m_badscopes["google_scopes"] = "not-a-list"
expect_value_error(lambda: connectors.validate_manifest(m_badscopes, hello_dir), "rejects non-list google_scopes", "google_scopes")

m_ns_ok = copy.deepcopy(valid_manifest)
m_ns_ok["tools"][0]["needs_scopes"] = ["https://www.googleapis.com/auth/hello.fake"]
norm_ns = connectors.validate_manifest(m_ns_ok, hello_dir)
ok(norm_ns["tools"][0]["needs_scopes"] == ["https://www.googleapis.com/auth/hello.fake"]
   and norm_ns["tools"][1]["needs_scopes"] == [],
   "validate_manifest accepts optional per-tool needs_scopes subset and defaults missing needs_scopes to []")

m_ns_notlist = copy.deepcopy(valid_manifest)
m_ns_notlist["tools"][0]["needs_scopes"] = "https://www.googleapis.com/auth/hello.fake"
expect_value_error(lambda: connectors.validate_manifest(m_ns_notlist, hello_dir),
                   "rejects non-list tool needs_scopes", "needs_scopes")

m_ns_empty = copy.deepcopy(valid_manifest)
m_ns_empty["tools"][0]["needs_scopes"] = [""]
expect_value_error(lambda: connectors.validate_manifest(m_ns_empty, hello_dir),
                   "rejects empty string in tool needs_scopes", "needs_scopes")

m_ns_undecl = copy.deepcopy(valid_manifest)
m_ns_undecl["tools"][0]["needs_scopes"] = ["https://www.googleapis.com/auth/calendar.events.owned"]
expect_value_error(lambda: connectors.validate_manifest(m_ns_undecl, hello_dir),
                   "rejects tool needs_scopes outside manifest google_scopes", "google_scopes")


# =============================================================================
print("3. AST import guard (connector modules + connector tests + tripwires)")
# =============================================================================
def ast_scan_tree(connectors_root):
    """Parse every connector runtime .py under connectors_root (skipping <connector>/tests/, matching the loader)."""
    found = {}
    if not os.path.isdir(connectors_root):
        return found
    for conn_name in sorted(os.listdir(connectors_root)):
        conn_folder = os.path.join(connectors_root, conn_name)
        if not os.path.isdir(conn_folder) or conn_name.startswith(".") or conn_name == "__pycache__":
            continue
        if conn_name == "golden" and not os.path.isfile(os.path.join(conn_folder, "manifest.json")):
            continue
        abs_conn = os.path.abspath(conn_folder)
        for root, dirs, files in os.walk(conn_folder):
            if os.path.abspath(root) == abs_conn:
                dirs[:] = sorted(d for d in dirs if d not in ("__pycache__", "tests"))
            else:
                dirs[:] = sorted(d for d in dirs if d != "__pycache__")
            for f in sorted(files):
                if not f.endswith(".py"):
                    continue
                full = os.path.join(root, f)
                ast.parse(open(full, encoding="utf-8").read(), filename=full)
                rel = os.path.relpath(full, connectors_root)
                found[rel] = connectors.scan_py_imports(full, conn_folder)
    return found


def _modules_in_folders(folders):
    names = set()
    for folder_name in folders:
        folder_path = os.path.join(str(_paths.CODE), folder_name)
        try:
            for f in os.listdir(folder_path):
                if f.endswith(".py") and os.path.isfile(os.path.join(folder_path, f)):
                    names.add(f[:-3])
        except OSError:
            pass
    return frozenset(names)


TEST_ALLOWED_HARNESS = frozenset({
    "_paths", "rivia_appkit", "rivia_connectors", "rivia_connector_settings", "rivia_registry", "rivia_toggles",
})
TEST_FORBIDDEN_EXPLICIT = frozenset({"rivia_emotion", "rivia_memory", "rivia_dream", "rivia_skills"})
TEST_FORBIDDEN_AREA_MODS = _modules_in_folders(("body", "mind", "memory"))


def scan_connector_test_imports(py_path, conn_folder):
    """Test-only AST import guard for connectors/<name>/tests/*.py."""
    tree = ast.parse(open(py_path, encoding="utf-8").read(), filename=py_path)
    stdlib = sys.stdlib_module_names
    own = connectors._own_module_names(conn_folder)
    folder_names = set(rivia_paths.FOLDERS)
    rivia_mods = connectors._rivia_code_module_names()
    violations = []

    def _check(mod_name):
        top = mod_name.split(".")[0]
        if top in folder_names:
            violations.append("disallowed Rivia folder import %r" % mod_name)
            return
        if top in TEST_FORBIDDEN_EXPLICIT or top in TEST_FORBIDDEN_AREA_MODS:
            violations.append("forbidden module import %r in connector test" % mod_name)
            return
        if top in TEST_ALLOWED_HARNESS:
            if mod_name != top:
                violations.append("disallowed dotted harness import %r" % mod_name)
            return
        if top.startswith("rivia_") or top == "rivia" or top in rivia_mods:
            violations.append("disallowed Rivia module import %r in connector test" % mod_name)
            return
        if top in stdlib or top in own:
            return
        violations.append("disallowed non-stdlib import %r in connector test" % mod_name)

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                _check(alias.name)
        elif isinstance(node, ast.ImportFrom) and not (node.level and node.level > 0) and node.module:
            _check(node.module)
    return violations


def ast_scan_connector_tests(connectors_root):
    """Scan connectors/*/tests/*.py under connectors_root with the test-only import rule."""
    found = {}
    if not os.path.isdir(connectors_root):
        return found
    for conn_name in sorted(os.listdir(connectors_root)):
        conn_folder = os.path.join(connectors_root, conn_name)
        tests_dir = os.path.join(conn_folder, "tests")
        if not os.path.isdir(tests_dir):
            continue
        for f in sorted(os.listdir(tests_dir)):
            if f.endswith(".py") and os.path.isfile(os.path.join(tests_dir, f)):
                full = os.path.join(tests_dir, f)
                rel = os.path.relpath(full, connectors_root)
                found[rel] = scan_connector_test_imports(full, conn_folder)
    return found


real_connectors_dir = os.path.join(str(_paths.CODE), "connectors")
real_scan = ast_scan_tree(real_connectors_dir)
ok(all(not v for v in real_scan.values()), "every .py under tablet/connectors/ passes import guard: %s" % real_scan)
real_test_scan = ast_scan_connector_tests(real_connectors_dir)
ok(all(not v for v in real_test_scan.values()),
   "every tablet/connectors/*/tests/*.py passes test-only import guard: %s" % real_test_scan)

fixture_scan = ast_scan_tree(FIXTURE_CONNECTORS)
ok(len(fixture_scan) >= 7, "guard scanned all 7 fixture connectors (non-vacuous): %s" % sorted(fixture_scan))
for clean_rel in (
    "hello/hello_connector.py",
    "with_tests/with_tests_connector.py",
    "broken_import/broken_connector.py",
    "bad_manifest/bad_connector.py",
    "exits_on_import/exits_connector.py",
    "bad_sig/bad_sig_connector.py",
):
    ok(clean_rel in fixture_scan and fixture_scan[clean_rel] == [],
       "clean fixture %s passes import guard" % clean_rel)
sneaky_hits = fixture_scan.get("sneaky/sneaky_connector.py", [])
ok(bool(sneaky_hits) and any("rivia_emotion" in h for h in sneaky_hits),
   "guard catches sneaky fixture importing rivia_emotion: %s" % sneaky_hits)

fixture_test_scan = ast_scan_connector_tests(FIXTURE_CONNECTORS)
ok("with_tests/tests/test_with_tests.py" in fixture_test_scan
   and fixture_test_scan["with_tests/tests/test_with_tests.py"] == [],
   "fixture connector test with_tests/tests/test_with_tests.py passes test-only guard: %s" % fixture_test_scan)

# Verify forbidden imports in a connector's tests/ are caught by the test-only guard.
bad_test_dir = os.path.join(TMP, "bad_test_connector")
os.makedirs(os.path.join(bad_test_dir, "tests"), exist_ok=True)
for bad_mod in ("rivia_emotion", "rivia_memory", "rivia_dream", "rivia_skills",
                "rivia_body_collect", "baseline", "rivia_embed"):
    tp = os.path.join(bad_test_dir, "tests", "test_%s.py" % bad_mod)
    with open(tp, "w", encoding="utf-8") as fh:
        fh.write("import %s\n" % bad_mod)
    hits = scan_connector_test_imports(tp, bad_test_dir)
    ok(bool(hits), "test-only guard refuses %r in connector tests/: %s" % (bad_mod, hits))

# Also verify folder-name and non-rivia core/mind module imports (e.g. baseline, core) are rejected.
probe_dir = os.path.join(TMP, "import_probe")
os.makedirs(probe_dir, exist_ok=True)
probe_py = os.path.join(probe_dir, "p.py")
with open(probe_py, "w", encoding="utf-8") as fh:
    fh.write("import baseline\nfrom core import rivia_store\nimport rivia_toggles\n")
probe_hits = connectors.scan_py_imports(probe_py, probe_dir)
ok(len(probe_hits) == 3, "AST guard rejects baseline, core.*, and rivia_toggles: %s" % probe_hits)

# Item 6: AST tripwires — one test per tripwire (checked both by scan_py_imports and by loader before exec).
TRIPWIRE_CASES = [
    ("dunder_import", 'def run():\n    return __import__("os")\n', "__import__"),
    ("importlib_import_module", 'import importlib\ndef run():\n    return importlib.import_module("os")\n', "importlib"),
    ("call_exec", 'def run():\n    exec("x = 1")\n', "exec"),
    ("call_eval", 'def run():\n    return eval("1 + 1")\n', "eval"),
    ("call_compile", 'def run():\n    return compile("1+1", "<x>", "eval")\n', "compile"),
    ("sys_modules", 'import sys\ndef run():\n    return list(sys.modules)\n', "import sys"),
    ("lit_dot_rivia", 'PATH = "~/.rivia/x"\ndef run():\n    return {"ok": True}\n', ".rivia"),
    ("lit_today_db", 'DB = "today.db"\ndef run():\n    return {"ok": True}\n', "today.db"),
    ("lit_dream_archive", 'D = "dream_archive"\ndef run():\n    return {"ok": True}\n', "dream_archive"),
    ("lit_token", 'K = "access_token"\ndef run():\n    return {"ok": True}\n', "token"),
    ("lit_backup_state", 'B = "backup-state.db"\ndef run():\n    return {"ok": True}\n', "backup-state"),
    ("lit_maps_key", 'M = "maps.key"\ndef run():\n    return {"ok": True}\n', "maps.key"),
]
tw_root = os.path.join(TMP, "tripwire_connectors")
for case_name, body_src, expect_frag in TRIPWIRE_CASES:
    conn_nm = "tw_" + case_name[:18]
    cdir = os.path.join(tw_root, conn_nm)
    os.makedirs(cdir, exist_ok=True)
    mfile = os.path.join(cdir, "mod.py")
    with open(mfile, "w", encoding="utf-8") as fh:
        # The canary now goes through the kit (a connector may no longer import os): if the module ever ran, open_db
        # would create the connector's data folder, which is checked below.
        fh.write("import rivia_appkit as kit\nkit.open_db(%r)\n" % conn_nm + body_src)
    with open(os.path.join(cdir, "manifest.json"), "w", encoding="utf-8") as fh:
        json.dump({
            "name": conn_nm, "label": conn_nm, "version": "0.1.0", "description": "tripwire test",
            "switch_title": conn_nm, "module": "mod.py", "remember_default": "none", "google_scopes": [],
            "tools": [{"name": conn_nm + "_run", "fn": "run", "kind": "reads", "time_budget_s": 5,
                       "description": "test tool", "summary": "test"}],
        }, fh)
    tw_hits = connectors.scan_py_imports(mfile, cdir)
    ok(bool(tw_hits) and any(expect_frag in h for h in tw_hits),
       "tripwire %s caught by AST scan: %s" % (case_name, tw_hits))

os.environ["RIVIA_CONNECTORS_DIR"] = tw_root
tw_loaded = connectors.load_all()
ok(len(tw_loaded) == len(TRIPWIRE_CASES) and all(a["ok"] is False for a in tw_loaded)
   and not any(os.path.exists(os.path.join(RIVIA_DIR, "connectors", "tw_" + n[:18])) for n, _b, _e in TRIPWIRE_CASES),
   "loader refuses all %d tripwire connectors BEFORE module execution" % len(TRIPWIRE_CASES))

# Item 1c: also verify *args, async def, and FastMCP dry-run failures are refused per-connector.
sig_root = os.path.join(TMP, "sig_connectors")
SIG_CASES = [
    ("var_args", "import rivia_appkit as kit\ndef run(*args) -> dict:\n    return kit.ok()\n", "*args"),
    ("async_fn", "import rivia_appkit as kit\nasync def run() -> dict:\n    return kit.ok()\n", "async"),
    ("bad_ann", "import rivia_appkit as kit\nclass Unserializable:\n    pass\ndef run(x: Unserializable) -> dict:\n    return kit.ok()\n", ""),
]
for cname, csrc, cfrag in SIG_CASES:
    conn_nm = "sig_" + cname
    cdir = os.path.join(sig_root, conn_nm)
    os.makedirs(cdir, exist_ok=True)
    with open(os.path.join(cdir, "mod.py"), "w", encoding="utf-8") as fh:
        fh.write(csrc)
    with open(os.path.join(cdir, "manifest.json"), "w", encoding="utf-8") as fh:
        json.dump({
            "name": conn_nm, "label": conn_nm, "version": "0.1.0", "description": "sig test",
            "switch_title": conn_nm, "module": "mod.py", "remember_default": "none", "google_scopes": [],
            "tools": [{"name": conn_nm + "_run", "fn": "run", "kind": "reads", "time_budget_s": 5,
                       "description": "test tool", "summary": "test"}],
        }, fh)
os.environ["RIVIA_CONNECTORS_DIR"] = sig_root
sig_loaded = {a["name"]: a for a in connectors.load_all()}
for cname, _csrc, cfrag in SIG_CASES:
    rec = sig_loaded["sig_" + cname]
    ok(rec["ok"] is False and bool(rec["error"]) and (not cfrag or cfrag in rec["error"]),
       "loader refuses %s tool function (%s)" % (cname, rec["error"]))
os.environ["RIVIA_CONNECTORS_DIR"] = FIXTURE_CONNECTORS


# =============================================================================
print("4. End-to-end real server (public_app): loader, switches, tools, DB 700/600, Hub status")
# =============================================================================
with socket.socket() as s:
    s.bind(("127.0.0.1", 0))
    PORT = s.getsockname()[1]

sys_path_before = list(sys.path)
server = uvicorn.Server(uvicorn.Config(rs.public_app(), host="127.0.0.1", port=PORT, log_level="warning"))
threading.Thread(target=server.run, daemon=True).start()
for _ in range(200):
    if server.started:
        break
    time.sleep(0.05)
ok(server.started, "real test server started despite broken_import, bad_manifest, sneaky, exits_on_import and bad_sig connectors")
ok(os.environ.get("RIVIA_TEST_SNEAKY_RAN") is None,
   "sneaky connector was refused by AST check BEFORE module execution")
ok("rivia_connector_hello" in sys.modules and hello_dir not in sys.path and FIXTURE_CONNECTORS not in sys.path,
   "hello loaded as rivia_connector_hello via spec_from_file_location without adding connector dir to sys.path")
ok(not os.path.exists(os.path.join(RIVIA_DIR, "connectors", "hello")),
   "loader never creates ~/rivia/connectors/<name>/ (created on first use by kit only)")

EXPECTED_GOOD_CONNECTORS = {"hello", "with_tests"}
EXPECTED_BAD_CONNECTORS = {"broken_import", "bad_manifest", "sneaky", "exits_on_import", "bad_sig"}
loaded_now = {a["name"]: a for a in connectors.loaded()}
ok(set(loaded_now) == (EXPECTED_GOOD_CONNECTORS | EXPECTED_BAD_CONNECTORS),
   "loaded() reports all 7 fixture connectors: %s" % sorted(loaded_now))
ok(loaded_now["hello"]["ok"] is True and loaded_now["hello"]["error"] is None
   and loaded_now["hello"]["tools"] == ["hello_greet", "hello_mark", "hello_peek", "hello_cloud"]
   and loaded_now["hello"]["switch"] is False and loaded_now["hello"]["data_bytes"] == 0,
   "hello loaded ok with switch off and 0 data_bytes: %s" % loaded_now["hello"])
ok(loaded_now["with_tests"]["ok"] is True and loaded_now["with_tests"]["error"] is None
   and loaded_now["with_tests"]["tools"] == ["with_tests_echo"]
   and loaded_now["with_tests"]["switch"] is False,
   "fixture connector with tests/ importing _paths and rivia_connectors loaded ok: %s" % loaded_now["with_tests"])
for bad_conn in sorted(EXPECTED_BAD_CONNECTORS):
    rec = loaded_now[bad_conn]
    ok(rec["ok"] is False and bool(rec["error"]) and ":" in rec["error"]
       and rec["tools"] == [] and rec["switch"] is False,
       "%s refused cleanly with reason (%s)" % (bad_conn, rec["error"]))
    ok(("connector.%s" % bad_conn) not in toggles.BY_ID,
       "refused connector %s left no switch in rivia_toggles" % bad_conn)
    ok(not [e for e in reg.REGISTRY if e.source == ("connector:%s" % bad_conn)],
       "refused connector %s left no tools in rivia_registry" % bad_conn)
ok("SystemExit" in loaded_now["exits_on_import"]["error"],
   "exits_on_import reports SystemExit: %s" % loaded_now["exits_on_import"]["error"])
ok("**kwargs" in loaded_now["bad_sig"]["error"],
   "bad_sig reports **kwargs refusal: %s" % loaded_now["bad_sig"]["error"])

BASE = "http://127.0.0.1:%d" % PORT
APP_TOK = ra.mint_door_token("app", 1)["token"]
ADMIN_TOK = ra.mint_door_token("admin", 1)["token"]


def get_json(path, token):
    req = urllib.request.Request(BASE + path, headers={"Authorization": "Bearer " + token})
    with urllib.request.urlopen(req, timeout=10) as r:
        return r.status, json.loads(r.read().decode())


def post_json(path, token, body):
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(body).encode("utf-8"),
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as r:
        return r.status, json.loads(r.read().decode())


async def run_e2e():
    RIVIA_URL = BASE + "/rivia/v1/mcp"
    HUB_URL = BASE + "/hub/v1/mcp"

    # (2) With connector.hello off by default, only built-ins are listed and direct calls return switched_off.
    async with Client(RIVIA_URL, auth=APP_TOK) as c:
        listed_off = {t.name for t in await c.list_tools()}
        greet_off = (await c.call_tool("hello_greet", {}, raise_on_error=False)).structured_content or {}
    ok(listed_off == {
        "check_myself", "my_tools", "my_recent_tool_use", "my_skills", "read_skill",
        "check_my_plan", "search_rules", "suggest_rule", "suggest_goal", "request_blueprint", "my_blueprints",
        "request_agent_job", "my_agent_jobs",
        "my_routine_notes", "my_mail_rules", "set_mail_rule", "my_talk_queue", "checkin_evidence", "my_triggers", "suggest_trigger", "add_trigger", "my_followups", "track_promise", "close_followup", "my_activity", "hand_off", "my_handoffs", "my_notebooks", "search_notebook", "add_note", "my_plugins", "plugin_parts", "my_plugin_drafts", "change_plugin_draft",
    }, "with connector.hello OFF (default), tools/list shows only the fifteen built-ins: %s" % sorted(listed_off))
    ok(greet_off == {"ok": False, "code": "switched_off"},
       "calling hello_greet while connector.hello is OFF returns switched_off: %s" % greet_off)

    st_p0, p0 = get_json("/phone/v1/ping", APP_TOK)
    ok(st_p0 == 200 and p0["switches"].get("connector.hello") is False
       and not any(sid.startswith("app.") for sid in p0["switches"])
       and p0["tool_budgets"] == {
           "check_my_plan": 10, "check_myself": 10, "my_blueprints": 5, "my_recent_tool_use": 5, "my_routine_notes": 5, "my_mail_rules": 5, "set_mail_rule": 5, "my_talk_queue": 5, "checkin_evidence": 5,
           "my_triggers": 5, "suggest_trigger": 5, "add_trigger": 5, "my_followups": 5, "track_promise": 5, "close_followup": 5, "my_activity": 5, "hand_off": 5, "my_handoffs": 5, "my_notebooks": 5, "search_notebook": 10, "add_note": 5, "my_plugins": 5,
           "plugin_parts": 5, "my_plugin_drafts": 5, "change_plugin_draft": 5,
           "my_agent_jobs": 5, "request_agent_job": 10,
           "my_skills": 5, "my_tools": 5, "read_skill": 5, "request_blueprint": 10, "search_rules": 10,
           "suggest_rule": 5, "suggest_goal": 5,
       },
       "ping shows connector.hello=false and only built-in tool_budgets while off")
    ver_off = p0["tools_version"]

    st_t0, t0 = get_json("/phone/v1/screens/toggles", APP_TOK)
    p_hello = [p for p in t0["pieces"] if p["id"] == "connector.hello"][0]
    ok(toggles.BY_ID["connector.hello"]["title"] == "Hello connector",
       "internal toggles.BY_ID['connector.hello'] uses renamed title 'Hello connector'")
    ok(st_t0 == 200 and p_hello["layer"] == 10 and p_hello["state"] == "off" and p_hello["title"] == "Hello connector",
       "GET /phone/v1/screens/toggles includes connector.hello at layer 10 (off) with title 'Hello connector': %s" % p_hello.get("title"))

    # (3) Turn connector.hello ON via toggles.set_switch (door app_button): reads tools appear, acting tool stays locked.
    toggles.set_switch("connector.hello", True, door="app_button", note="enable hello connector")
    async with Client(RIVIA_URL, auth=APP_TOK) as c:
        listed_on_locked = {t.name for t in await c.list_tools()}
        greet_on = (await c.call_tool("hello_greet", {}, raise_on_error=False)).structured_content or {}
        mark_locked = (await c.call_tool("hello_mark", {"note": "should-fail"}, raise_on_error=False)).structured_content or {}

    ok(listed_on_locked == {"check_myself", "my_tools", "my_recent_tool_use", "my_skills", "read_skill",
                            "check_my_plan", "search_rules", "suggest_rule", "suggest_goal", "request_blueprint", "my_blueprints",
                            "request_agent_job", "my_agent_jobs",
                            "my_routine_notes", "my_mail_rules", "set_mail_rule", "my_talk_queue", "checkin_evidence", "my_triggers", "suggest_trigger", "add_trigger", "my_followups", "track_promise", "close_followup", "my_activity", "hand_off", "my_handoffs", "my_notebooks", "search_notebook", "add_note", "my_plugins", "plugin_parts", "my_plugin_drafts", "change_plugin_draft", "hello_greet", "hello_peek", "hello_cloud"},
       "turning connector.hello ON lists only hello reads tools while hello_mark is locked: %s" % sorted(listed_on_locked))
    ok(mark_locked == {"ok": False, "code": "locked"},
       "direct call to locked acting tool hello_mark returns locked: %s" % mark_locked)
    ok(greet_on == {"ok": True, "greeting": "hi"},
       "calling hello_greet works: %s" % greet_on)

    st_p_lock, p_lock = get_json("/phone/v1/ping", APP_TOK)
    ok(st_p_lock == 200 and p_lock["tools_version"] != ver_off
       and "hello_mark" not in p_lock["tool_budgets"]
       and p_lock["tool_budgets"].get("hello_greet") == 5,
       "ping excludes locked hello_mark from tool_budgets")
    ver_locked = p_lock["tools_version"]

    # Unlock hello_mark through POST /phone/v1/settings/connectors (door app_button).
    st_ul, ul_rep = post_json("/phone/v1/settings/connectors", APP_TOK,
                              {"connector": "hello", "tool": "hello_mark", "unlocked": True})
    ok(st_ul == 200 and ul_rep.get("ok") is True and ul_rep.get("unlocked") is True,
       "POST /phone/v1/settings/connectors unlocks hello_mark: %s" % ul_rep)

    async with Client(RIVIA_URL, auth=APP_TOK) as c:
        listed_on = {t.name for t in await c.list_tools()}
        mt_on = (await c.call_tool("my_tools", {}, raise_on_error=False)).structured_content or {}
        mark_on = (await c.call_tool("hello_mark", {"note": "first-mark"}, raise_on_error=False)).structured_content or {}

    ok(listed_on == {"check_myself", "my_tools", "my_recent_tool_use", "my_skills", "read_skill",
                     "check_my_plan", "search_rules", "suggest_rule", "suggest_goal", "request_blueprint", "my_blueprints",
                     "request_agent_job", "my_agent_jobs",
                     "my_routine_notes", "my_mail_rules", "set_mail_rule", "my_talk_queue", "checkin_evidence", "my_triggers", "suggest_trigger", "add_trigger", "my_followups", "track_promise", "close_followup", "my_activity", "hand_off", "my_handoffs", "my_notebooks", "search_notebook", "add_note", "my_plugins", "plugin_parts", "my_plugin_drafts", "change_plugin_draft", "hello_greet", "hello_mark", "hello_peek", "hello_cloud"},
       "unlocking hello_mark makes all hello tools appear in tools/list: %s" % sorted(listed_on))
    mt_map = {t["name"]: t for t in mt_on["tools"]}
    ok(mt_map["hello_greet"]["label"] == "Hello" and mt_map["hello_greet"]["kind"] == "reads"
       and mt_map["hello_mark"]["label"] == "Hello" and mt_map["hello_mark"]["kind"] == "acts"
       and mt_map["hello_mark"]["mode"] == 1,
       "my_tools reports hello tools with label 'Hello', kinds reads/acts, and mode 1")

    call_rows = tools.list_call_rows(limit=50, door="app", tool="hello_greet")
    ok(any(r["ok"] is True and r["door"] == "app" and r["tool"] == "hello_greet" for r in call_rows),
       "hello_greet call is logged in core.db calls (door app)")

    st_p1, p1 = get_json("/phone/v1/ping", APP_TOK)
    ok(st_p1 == 200 and p1["tools_version"] != ver_off and p1["tools_version"] != ver_locked
       and p1["switches"].get("connector.hello") is True
       and p1["tool_budgets"].get("hello_greet") == 5
       and p1["tool_budgets"].get("hello_mark") == 8
       and p1["tool_budgets"].get("hello_peek") == 5
       and p1["tool_budgets"].get("hello_cloud") == 10,
       "ping tools_version changed on unlock and tool_budgets includes hello tools: %s" % p1["tool_budgets"])

    # (4) At mode 1, hello_mark returns needs_confirm without writing hello.db; confirming writes hello.db (700/600).
    ok(mark_on.get("ok") is True and mark_on.get("status") == "needs_confirm"
       and isinstance(mark_on.get("confirm_id"), str) and len(mark_on["confirm_id"]) == 16,
       "hello_mark at mode 1 returns needs_confirm: %s" % mark_on)
    hello_data_dir = os.path.join(RIVIA_DIR, "connectors", "hello")
    hello_db_path = os.path.join(hello_data_dir, "hello.db")
    ok(not os.path.exists(hello_db_path), "hello_mark at mode 1 did not write hello.db before Confirm")
    st_cf, cf_rep = post_json("/phone/v1/settings/connectors/confirm", APP_TOK,
                              {"id": mark_on["confirm_id"], "decision": "confirm"})
    ok(st_cf == 200 and cf_rep.get("ok") is True and cf_rep.get("state") == "confirmed",
       "Confirm tap runs hello_mark: %s" % cf_rep)
    ok(os.path.isdir(hello_data_dir) and stat.S_IMODE(os.stat(hello_data_dir).st_mode) == 0o700,
       "hello connector data folder exists under temp RIVIA_DIR with mode 700")
    ok(os.path.isfile(hello_db_path) and stat.S_IMODE(os.stat(hello_db_path).st_mode) == 0o600,
       "hello.db exists with mode 600")
    con = sqlite3.connect(hello_db_path)
    try:
        rows = con.execute("select note from marks").fetchall()
    finally:
        con.close()
    ok(rows == [("first-mark",)], "confirmed hello_mark wrote its row to hello.db: %s" % rows)

    # (7) Hub status parts.connectors lists hello ok (switch on, data_bytes > 0) and the refused connectors.
    async with Client(HUB_URL, auth=ADMIN_TOK) as hc:
        hub_st = (await hc.call_tool("status", {}, raise_on_error=False)).structured_content or {}
    ok(hub_st.get("ok") is True and isinstance(hub_st.get("parts"), dict)
       and isinstance(hub_st["parts"].get("connectors"), list),
       "Hub status returns parts.connectors list")
    hub_conns = {a["name"]: a for a in hub_st["parts"]["connectors"]}
    ok(set(hub_conns) == (EXPECTED_GOOD_CONNECTORS | EXPECTED_BAD_CONNECTORS),
       "Hub status parts.connectors lists hello, with_tests and all five refused connectors")
    ok(hub_conns["hello"]["ok"] is True and hub_conns["hello"]["label"] == "Hello"
       and hub_conns["hello"]["version"] == "1.0.0" and hub_conns["hello"]["switch"] is True
       and hub_conns["hello"]["tools"] == ["hello_greet", "hello_mark", "hello_peek", "hello_cloud"]
       and hub_conns["hello"]["data_bytes"] > 0 and hub_conns["hello"]["error"] is None,
       "Hub status reports hello ok, switch on, tools and non-zero data_bytes: %s" % hub_conns["hello"])
    ok(hub_conns["with_tests"]["ok"] is True and hub_conns["with_tests"]["switch"] is False,
       "Hub status reports with_tests ok and switch off")
    for bad_conn in sorted(EXPECTED_BAD_CONNECTORS):
        ok(hub_conns[bad_conn]["ok"] is False and bool(hub_conns[bad_conn]["error"]),
           "Hub status reports %s failed with reason: %s" % (bad_conn, hub_conns[bad_conn]["error"]))


asyncio.run(run_e2e())
server.should_exit = True


# =============================================================================
print("5. Reset-trap survival across reload without hello, and RIVIA_CONNECTORS=0")
# =============================================================================
# Turn l7 OFF alongside saved connector.hello=True.
toggles.set_switch("l7", False, door="app_button", note="keep l7 off across missing connector")
saved_before = json.load(open(toggles.path()))["choices"]
ok(saved_before.get("connector.hello") is True and saved_before.get("l7") is False,
   "toggles.json has both connector.hello=True and l7=False before reload")

# Reload with an empty connectors folder (hello missing).
empty_conns = os.path.join(TMP, "empty_connectors")
os.makedirs(empty_conns, exist_ok=True)
os.environ["RIVIA_CONNECTORS_DIR"] = empty_conns
connectors.load_all()
ok(connectors.loaded() == [] and "connector.hello" not in toggles.BY_ID,
   "reloading without hello unregisters connector.hello")
ok(not toggles.runs("l7"), "missing connector.hello does NOT reset l7 to default")
v_missing = toggles.view()
ok(bool(v_missing["problems"]) and "connector.hello" in v_missing["problems"][0],
   "missing connector.hello is noted plainly in problems")
toggles.set_switch("l5", False, door="app_button")
saved_mid = json.load(open(toggles.path()))["choices"]
ok(saved_mid.get("connector.hello") is True and saved_mid.get("l7") is False and saved_mid.get("l5") is False,
   "set_switch preserves saved connector.hello=True while hello is missing: %s" % saved_mid)

# Reload with hello back: saved connector.hello=True applies immediately!
os.environ["RIVIA_CONNECTORS_DIR"] = FIXTURE_CONNECTORS
connectors.load_all()
ok(toggles.runs("connector.hello") is True and not toggles.runs("l7") and not toggles.runs("l5")
   and toggles.view()["problems"] == [],
   "reloading with hello back restores connector.hello=True, keeps other switches, and clears problems")

# (6) RIVIA_CONNECTORS=0 loads nothing.
os.environ["RIVIA_CONNECTORS"] = "0"
res_off = connectors.load_all()
ok(res_off == [] and connectors.loaded() == []
   and not [e for e in reg.REGISTRY if e.source.startswith("connector:")]
   and [p["id"] for p in toggles.P if p["layer"] == 10] == ["speak.on_own", "agent.jobs.on", "ctx", "ctx.presence", "triggers", "ctx.location", "ctx.wifi", "ctx.motion", "notebooks", "health.data.on", "research.on"],
   "RIVIA_CONNECTORS=0 leaves only the independent speech, agent and context switches at layer 10")
os.environ.pop("RIVIA_CONNECTORS", None)

# Item 1b: build_doors catches any BaseException (except KeyboardInterrupt) from load_all and reports name="*".
orig_load_all = connectors.load_all
try:
    def _boom_loader():
        raise SystemExit("loader died")
    connectors.load_all = _boom_loader
    rs.build_doors()
    lp_boom = connectors.loaded()
    ok(len(lp_boom) == 1 and lp_boom[0]["name"] == "*" and lp_boom[0]["ok"] is False
       and "SystemExit" in (lp_boom[0]["error"] or ""),
       "build_doors catches BaseException from load_all and records wildcard '*' error: %s" % lp_boom)
    ok(rs.loaded_parts()["connectors"] == lp_boom
       and set(rs.rivia_tool_names()) == {
           "check_myself", "my_tools", "my_recent_tool_use", "my_skills", "read_skill",
           "check_my_plan", "search_rules", "suggest_rule", "suggest_goal", "request_blueprint", "my_blueprints",
           "request_agent_job", "my_agent_jobs",
           "my_routine_notes", "my_mail_rules", "set_mail_rule", "my_talk_queue", "checkin_evidence", "my_triggers", "suggest_trigger", "add_trigger", "my_followups", "track_promise", "close_followup", "my_activity", "hand_off", "my_handoffs", "my_notebooks", "search_notebook", "add_note", "my_plugins", "plugin_parts", "my_plugin_drafts", "change_plugin_draft",
       },
       "after a loader crash, built-in tools still install and loaded_parts reports the '*' error")

    def _kb_loader():
        raise KeyboardInterrupt()
    connectors.load_all = _kb_loader
    kb_propagated = False
    try:
        rs.build_doors()
    except KeyboardInterrupt:
        kb_propagated = True
    ok(kb_propagated, "KeyboardInterrupt still propagates out of build_doors()")
finally:
    connectors.load_all = orig_load_all
    os.environ["RIVIA_CONNECTORS_DIR"] = empty_conns
    rs.build_doors()
    os.environ["RIVIA_CONNECTORS_DIR"] = FIXTURE_CONNECTORS


# =============================================================================
print("6. Hub page Connectors section check & automatic per-connector test discovery")
# =============================================================================
hub_html = os.path.join(str(_paths.REPO), "public", "index.html")
if os.path.isfile(hub_html):
    html_src = open(hub_html, encoding="utf-8").read()
    ok("statusConnectorsCard" in html_src and "statusConnectorsKv" in html_src and "renderStatusConnectors" in html_src
       and "st.parts.connectors" in html_src,
       "public/index.html renders the Status view Connectors section from st.parts.connectors")

# Load real tablet/connectors/ cleanly and verify calendar loads off by default without changing Rivia's door.
os.environ["RIVIA_CONNECTORS_DIR"] = real_connectors_dir
try:
    real_loaded = {a["name"]: a for a in connectors.load_all()}
    ok(bool(real_loaded) and all(a["ok"] is True for a in real_loaded.values()),
       "every real connector under tablet/connectors/ loads cleanly: %s" % sorted(real_loaded))
    ok("calendar" in real_loaded
       and real_loaded["calendar"]["ok"] is True
       and real_loaded["calendar"]["switch"] is False
       and real_loaded["calendar"]["tools"] == [
           "calendar_list_events",
           "calendar_find_free_time",
           "calendar_add_event",
           "calendar_change_event",
           "calendar_delete_event",
           "calendar_reminder_add",
           "calendar_reminder_list",
           "calendar_reminder_delete",
       ],
       "real calendar connector loads with switch off and all 8 tools (3 reminder tools, Dec 18): %s" % real_loaded.get("calendar"))
    ok(set(reg.listed_names()) == {
        "check_myself", "my_tools", "my_recent_tool_use", "my_skills", "read_skill",
        "check_my_plan", "search_rules", "suggest_rule", "suggest_goal", "request_blueprint", "my_blueprints",
        "request_agent_job", "my_agent_jobs",
        "my_routine_notes", "my_mail_rules", "set_mail_rule", "my_talk_queue", "checkin_evidence", "my_triggers", "suggest_trigger", "add_trigger", "my_followups", "track_promise", "close_followup", "my_activity", "hand_off", "my_handoffs", "my_notebooks", "search_notebook", "add_note", "my_plugins", "plugin_parts", "my_plugin_drafts", "change_plugin_draft",
    }, "with real connectors installed and switched off (default), Rivia's door still lists only the 28 built-ins")
finally:
    os.environ["RIVIA_CONNECTORS_DIR"] = FIXTURE_CONNECTORS
    connectors.load_all()

# Automatically run every tablet/connectors/<name>/tests/test_*.py via subprocess.
conn_test_files = []
if os.path.isdir(real_connectors_dir):
    for conn_name in sorted(os.listdir(real_connectors_dir)):
        tdir = os.path.join(real_connectors_dir, conn_name, "tests")
        if os.path.isdir(tdir):
            for tf in sorted(os.listdir(tdir)):
                if tf.startswith("test_") and tf.endswith(".py"):
                    conn_test_files.append(os.path.join(tdir, tf))
for tp in conn_test_files:
    r = subprocess.run([sys.executable, tp], capture_output=True, text=True, timeout=120)
    ok(r.returncode == 0, "connector test %s passes (%s)" % (os.path.relpath(tp, real_connectors_dir), (r.stderr or r.stdout)[-300:]))
ok(bool(conn_test_files) and any("calendar" in p for p in conn_test_files),
   "discovered and ran tablet/connectors/<name>/tests/test_*.py (%d connector test file(s))" % len(conn_test_files))


# =============================================================================
print("7. Grep check: zero connector-sense 'plugin' remaining under tablet/")
# =============================================================================
COMPAT_ONLY_PLUGIN_FILES = {
    # Tablet data and MCP compatibility, plus phone route retirement tests
    "core/rivia_connector_compat.py",
    "tests/test_connector_compat.py",
    "tests/test_connector_data.py",  # old-key read tests (spec 3.4: old "plugin" key still read)
    # This grep check itself
    "tests/test_connectors.py",
    # Wave 2 (T170): bundle-sense plugins ("@sample"), never connectors
    "core/rivia_plugins.py", "doors/rivia_plugins_app.py", "doors/rivia_turn_app.py", "core/rivia_toggles.py",
    # Typed context fixtures exercise @mentions, never connector names.
    "tests/bench_turn_speed.py", "tests/test_turn_speed.py",
    "plugins/README.md", "tests/test_plugins.py", "tests/test_toggles.py", "tests/test_builder.py",
    "rivia.sh", "rivia_server.py", "doors/rivia_phone_paths.py", "tests/test_layout.py", "tests/test_phone_paths.py",
    "tests/test_wave2.py", "tests/test_wave3.py", "tests/test_admin_door.py", "tests/test_connector_depends.py", "tests/test_core_split.py", "tests/test_fixed_logging.py", "tests/test_ping_resend.py", "tests/test_public_e2e.py", "tests/test_routines.py", "tests/test_rules.py", "tests/test_rivia_door.py", "tests/test_connectors_plumbing.py", "connectors/gmail/tests/test_gmail.py", "connectors/calendar/tests/test_calendar.py", "connectors/maps/tests/test_maps.py", "core/rivia_connectors.py", "memory/rivia_import.py",
    # The user-built plugin store, its queue integration and the two end-to-end fixtures.
    "core/rivia_own_plugins.py", "core/rivia_speak.py", "tests/test_own_plugins.py", "tests/test_drive_backup.py",
}
# Mixed files containing BUNDLE-sense 'plugin' (spec 3.6): NEVER exempted as whole files;
# every line mentioning 'plugin' must match one of the explicit BUNDLE line patterns below.
BUNDLE_PLUGIN_FILES = {
    "core/rivia_perf.py",
    "core/rivia_builder.py",
    "doors/rivia_registry.py",
    "tests/test_builder.py",
    "tests/test_blueprint_tool_text.py",
    "core/rivia_gcal.py",
    "core/rivia_routines.py",
    "core/rivia_rules.py",
    "doors/rivia_memory_app.py",
    "tests/test_earlier_today.py",
    "tests/test_self_facts.py",
}
ALLOWED_BUNDLE_PLUGIN_PATTERNS = (
    re.compile(r'^STAGES = frozenset\(\("line", "memory", "actions", "notes", "approvals", "talk", "plugins",'),
    # Piece-type tuple / prompt / docstring listing ("tool", "skill", "routine", "plugin")
    re.compile(r'(?:tool["\']?,\s*["\']?)?skill["\']?,\s*["\']?routine["\']?(?:,\s*|\s+or\s+)["\']?plugin', re.I),
    # Blueprint piece dict {"type": "plugin", ...} or piece_type/ptype check
    re.compile(r'["\']type["\']\s*:\s*["\']plugin["\']'),
    re.compile(r'\b(?:ptype|piece_type)\s*[=!]=\s*["\']plugin["\']'),
    re.compile(r'["\']plugin["\']\s*:\s*bundles_set\b'),
    # Explicit bundle / piece explanations in comments, descriptions, error messages, test labels
    re.compile(r'plugin\s*(?:=\s*a\s+bundle|\(bundle\)|bundles?)', re.I),
    re.compile(r'piece\s+of\s+type\s+[\'"]plugin[\'"]', re.I),
    re.compile(r'new\s+tool\s+piece,\s*not\s+a\s+plugin\b', re.I),
    # "a plugin piece" is always the bundle piece type (decision 45 wording)
    re.compile(r'\bplugin\s+piece\b', re.I),
    # Wave 2 (T170): the my_plugins tool is about @-bundles
    re.compile(r'plugins_on|startswith\("plugin\."\)|my_plugins|rivia_plugins|plugins Jordan has switched on|plugin\'s instructions|A plugin only suggests|A plugin has its switch under Connectors, Plugins'),
    # T296 plugin draft tools, linked plans, and live rules.
    re.compile(r'rivia_own_plugins|plugin_draft|PluginDraftChange|plugin_parts|_plugin_chat|plugin_text|plugin_rules|unreadable_plugins|PluginError'),
    re.compile(r'plugin (draft|parts fit|needs|plan|routine tick|rules unavailable|transaction)|plugin.s rules couldn.t|his plugins|plugins with him|Connectors, Plugins|wants a plugin in chat|plugin name and version', re.I),
    re.compile(r'== "plugin"$|version, plugin =|"plugin": plugin,|and plugin is None|plugin = "plugin"|column plugin text|if "plugin" not in columns|builder.requests.*decided_at,plugin|from requests.*|prepare_plugin_plan|save_plugin_plan|for item in plugin\["items"\]'),
    re.compile(r'Open the plugin to change its plan|plugin building to drafts|A plugin starts as a draft|^BACKUP_DBS = '),
    re.compile(r'plugin="", changes=|even if he never says plugin|p\.get\("type"\) == "plugin"|'
               r'for kind in \("routine", "skill", "plugin"\)|cur_status, cur_note, cur_version, plugin|'
               r'if withdraw and \(plugin is not None'),
)


def _is_allowed_bundle_plugin_line(line):
    return any(p.search(line) for p in ALLOWED_BUNDLE_PLUGIN_PATTERNS)


# Guard self-check: connector-sense 'plugin' lines MUST NOT match the BUNDLE allow-patterns.
for bad_sample in (
    'def clean_plugin(name):',
    'return {"plugin": "hello"}',
    'def search_rules(query: str, plugin: str | None = None):',
    'return 404, {"ok": False, "code": "unknown_plugin", "error": "unknown plugin"}',
    'if kind == "plugin":',
    'missing.append("plugin %s (off)" % name)',
):
    ok(not _is_allowed_bundle_plugin_line(bad_sample),
       "BUNDLE line-pattern guard rejects connector-sense line: %s" % bad_sample)

stray_plugin_hits = []
bundle_plugin_hits = 0
tablet_root = str(_paths.CODE)
for root, dirs, files in os.walk(tablet_root):
    dirs[:] = sorted(d for d in dirs if d != "__pycache__")
    for fn in sorted(files):
        if not fn.endswith((".py", ".md", ".json", ".sh")):
            continue
        full = os.path.join(root, fn)
        rel = os.path.relpath(full, tablet_root).replace(os.sep, "/")
        if rel in COMPAT_ONLY_PLUGIN_FILES:
            continue
        try:
            text = open(full, encoding="utf-8").read()
        except OSError:
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            if "plugin" in line.lower():
                if rel in BUNDLE_PLUGIN_FILES and _is_allowed_bundle_plugin_line(line):
                    bundle_plugin_hits += 1
                else:
                    stray_plugin_hits.append("%s:%d: %s" % (rel, lineno, line.strip()[:100]))
ok(bundle_plugin_hits >= 10,
   "line-pattern grep actually inspected BUNDLE-sense 'plugin' lines (non-vacuous: %d lines)" % bundle_plugin_hits)
ok(not stray_plugin_hits,
   "no connector-sense 'plugin' remains outside compat module and explicit BUNDLE lines: %s" % stray_plugin_hits[:10])


if FAIL_LABELS:
    print("\nFailed checks:")
    for _lbl in FAIL_LABELS:
        print("  FAIL ·", _lbl)
# Dec 18 (reminders): a read-only accessor for when Jordan's quiet hours end; "09:00" when unreadable.
import rivia_speak as _speak_for_kit  # noqa: E402
_orig_gs = _speak_for_kit.get_settings
try:
    _speak_for_kit.get_settings = lambda: {"quiet_start": "22:00", "quiet_end": "07:30"}
    ok(appkit.quiet_hours_end() == "07:30", "quiet_hours_end reads the speaking-up settings")
    _speak_for_kit.get_settings = lambda: {"quiet_end": "07:30\n"}
    ok(appkit.quiet_hours_end() == "09:00", "a quiet_end with a trailing newline falls back to 09:00")
    _speak_for_kit.get_settings = lambda: {"quiet_end": "7:30pm"}
    ok(appkit.quiet_hours_end() == "09:00", "a malformed quiet_end falls back to 09:00")

    def _boom():
        raise RuntimeError("db gone")
    _speak_for_kit.get_settings = _boom
    ok(appkit.quiet_hours_end() == "09:00", "an error falls back to 09:00")
finally:
    _speak_for_kit.get_settings = _orig_gs
print("quiet_hours_end checks ok")

# Dec 18 (reminders): Google list paging through the kit, so connector code never names the page-token field.
ok(appkit.google_next_page({"a": 1}, {"nextPageToken": "p2"}) == {"a": 1, "pageToken": "p2"}, "next page params")
ok(appkit.google_next_page({"a": 1}, {"items": []}) is None and appkit.google_next_page({}, None) is None,
   "no next page -> None")
ok(appkit.google_next_page(["not", "a", "dict"], {"nextPageToken": "p2"}) is None, "odd params -> None, no raise")
print("google_next_page checks ok")

print("\n%d checks, %d failed" % (CHECKS, FAILED))
sys.exit(1 if FAILED else 0)

