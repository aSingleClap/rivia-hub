"""Unit tests for the Scripts in files connector (tablet/connectors/scripts/).

Throwaway RIVIA_DIR and temp token file; never touches ~/rivia, ~/.rivia or Google.
    python tablet/connectors/scripts/tests/test_scripts.py
"""
import importlib.util
import json
import os
import shutil
import sys
import tempfile

CONNECTOR_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
TABLET_DIR = os.path.abspath(os.path.join(CONNECTOR_DIR, "..", ".."))
TESTS_DIR = os.path.join(TABLET_DIR, "tests")
if TESTS_DIR not in sys.path:
    sys.path.insert(0, TESTS_DIR)

TMP = tempfile.mkdtemp()
DOT = os.path.join(TMP, "dot")
os.makedirs(DOT, mode=0o700)
RIVIA_DIR = os.path.join(TMP, "rivia")
os.makedirs(os.path.join(RIVIA_DIR, "logs"), exist_ok=True)
os.makedirs(os.path.join(RIVIA_DIR, "state"), exist_ok=True)

os.environ.update(
    HOME=TMP,
    RIVIA_DIR=RIVIA_DIR,
    RIVIA_HOME=RIVIA_DIR,
    RIVIA_DOTDIR=DOT,
    RIVIA_DB=os.path.join(TMP, "auth.db"),
    RIVIA_ADMIN_TOKEN_PATH=os.path.join(DOT, "admin.token"),
    RIVIA_GOOGLE_TOKEN_PATH=os.path.join(DOT, "google_token.json"),
)
for _k in ("RIVIA_CONNECTORS_DIR", "RIVIA_APPS_DIR"):
    os.environ.pop(_k, None)

import _paths  # noqa: E402
_paths.add_code_to_path()

import rivia_appkit as kit  # noqa: E402
import rivia_connectors as connectors  # noqa: E402
import rivia_google_scripts as guard  # noqa: E402

_spec = importlib.util.spec_from_file_location("scripts_connector_unit", os.path.join(CONNECTOR_DIR, "scripts_connector.py"))
scripts_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(scripts_mod)

FAILED = []
CHECKS = 0


def ok(cond, label):
    global CHECKS
    CHECKS += 1
    if cond:
        print("  ok ·", label)
    else:
        print("FAIL ·", label)
        FAILED.append(label)


# 1. Manifest & AST allow-list (with the three kit functions allowed until core wires them)
manifest = json.load(open(os.path.join(CONNECTOR_DIR, "manifest.json"), encoding="utf-8"))
norm = connectors.validate_manifest(manifest, CONNECTOR_DIR)
ok(norm["name"] == "scripts" and norm["label"] == "Scripts in files"
   and norm["remember_default"] == "note"
   and norm["google_scopes"] == ["https://www.googleapis.com/auth/script.projects"],
   "manifest validates with script.projects scope and remember_default='note'")
tool_map = {t["name"]: t for t in norm["tools"]}
ok(set(tool_map) == {"scripts_list", "scripts_read", "scripts_add", "scripts_change"},
   "manifest declares exactly the 4 tools")
ok(tool_map["scripts_read"]["untrusted_output"] is True
   and tool_map["scripts_list"]["needs_scopes"] == []
   and tool_map["scripts_read"]["needs_scopes"] == ["https://www.googleapis.com/auth/script.projects"]
   and tool_map["scripts_add"]["needs_scopes"] == ["https://www.googleapis.com/auth/script.projects"]
   and tool_map["scripts_change"]["needs_scopes"] == ["https://www.googleapis.com/auth/script.projects"],
   "needs_scopes on the 3 Google-calling tools and untrusted_output on scripts_read")

orig_kit_pub = connectors.KIT_PUBLIC
connectors.KIT_PUBLIC = connectors.KIT_PUBLIC | frozenset({"own_google_file", "describe_script", "script_files"})
connectors._PUBLIC_CACHE.clear()
try:
    connectors.check_connector_imports(CONNECTOR_DIR)
    ok(True, "scripts_connector.py passes AST allow-list (with its three kit functions in KIT_PUBLIC)")
finally:
    connectors.KIT_PUBLIC = orig_kit_pub
    connectors._PUBLIC_CACHE.clear()

# 2. code_problem unit checks: safe code, size, top-level function, every banned word + this[
ok(guard.code_problem("function TAXED(price) {\n  return price * 1.07;\n}") is None,
   "allows simple formula function")
ok(guard.code_problem("function evaluate(session) {\n  var myFunction = mythis[0];\n  return session + myFunction;\n}") is None,
   "whole-word & case-sensitive check allows evaluate, session, myFunction, mythis[0]")
ok(guard.code_problem("") is not None, "refuses empty code")
ok(guard.code_problem("function f() {}\n" + "a" * 20_000) is not None, "refuses >20,000 chars")
ok(guard.code_problem("// function hidden() {}\nvar x = 'function str() {}';") is not None,
   "refuses code with no top-level function")
ok(guard.code_problem("var obj = { a: function nested() {} };") is not None,
   "refuses nested function with no top-level function")

ALL_BANNED = (
    "UrlFetchApp", "GmailApp", "MailApp", "DriveApp", "CalendarApp", "ContactsApp",
    "ScriptApp", "HtmlService", "ContentService", "CardService", "GroupsApp", "FormApp",
    "SitesApp", "Session", "Jdbc", "openById", "openByUrl", "eval", "Function",
    "constructor", "globalThis", "WebAssembly", "import", "require", "__proto__",
)
for word in ALL_BANNED:
    p_code = guard.code_problem("function f() { return %s; }" % word)
    p_comm = guard.code_problem("function f() { // %s\n return 1; }" % word)
    p_str = guard.code_problem('function f() { return "%s"; }' % word)
    ok(p_code is not None and p_comm is not None and p_str is not None and "\n" not in p_code,
       "refuses banned word %s in code, comment, and string" % word)
ok(guard.code_problem("function f() { return this['x']; }") is not None, "refuses this[")
ok(guard.code_problem("function f() { return this ['x']; }") is not None, "refuses this [")

# 3. Card summary text & pre-flight checks with patched kit.own_google_file
FAKE_FILES = {
    "sheet_1": {"id": "sheet_1", "kind": "sheet", "title": "Budget", "link": "https://docs.google.com/spreadsheets/d/sheet_1/edit"},
    "doc_1": {"id": "doc_1", "kind": "doc", "title": "Notes", "link": "https://docs.google.com/document/d/doc_1/edit"},
}


def fake_own_file(ref):
    if ref in FAKE_FILES:
        return FAKE_FILES[ref]
    low = ref.lower()
    if low == "dup":
        return {"ambiguous": [FAKE_FILES["sheet_1"], FAKE_FILES["doc_1"]]}
    for rec in FAKE_FILES.values():
        if rec["title"].lower() == low:
            return rec
    return None


KIT_NAMES = {"own_google_file": fake_own_file, "describe_script": guard.describe_code, "script_files": guard.script_files}
orig_kit = {name: getattr(kit, name, None) for name in KIT_NAMES}
for name, fn in KIT_NAMES.items():
    setattr(kit, name, fn)
try:
    s_menu = scripts_mod.script_add_summary(
        "Budget",
        "Add a Sort menu item",
        "function onOpen() { SpreadsheetApp.getUi().createMenu('Tools').addItem('Sort', 'sortByDate').addToUi(); }\n"
        "function sortByDate() { return 1; }\n",
    )
    ok(s_menu.startswith('Add a script to Google Sheet "Budget": Add a Sort menu item.')
       and "Runs by itself when you open the file." in s_menu
       and "New functions: sortByDate." in s_menu
       and s_menu.endswith("It can't reach anything outside this file.")
       and len(s_menu) <= 300,
       "menu script card text matches spec: %s" % s_menu)

    s_edit = scripts_mod.script_add_summary(
        "Budget",
        "Stamp the date when a row is edited",
        "function onEdit(e) { e.range.offset(0, 1).setValue(new Date()); }",
    )
    ok("Runs by itself when you edit it." in s_edit
       and "New functions:" not in s_edit
       and s_edit.endswith("It can't reach anything outside this file.")
       and len(s_edit) <= 300,
       "onEdit script card text matches spec: %s" % s_edit)

    s_formula = scripts_mod.script_add_summary(
        "Budget",
        "Add a TAXED formula",
        "function TAXED(price) { return price * 1.07; }",
    )
    ok("Runs by itself" not in s_formula
       and "New functions: TAXED." in s_formula
       and s_formula.endswith("It can't reach anything outside this file.")
       and len(s_formula) <= 300,
       "formula script card text omits 'Runs by itself': %s" % s_formula)

    s_both = scripts_mod.script_change_summary(
        "Budget",
        "Update tax and sorting helpers",
        "function onOpen() {}\nfunction onEdit(e) {}\nfunction TAXED(x) { return x; }\nfunction sortByDate() {}",
    )
    ok(s_both.startswith('Change the script in Google Sheet "Budget":')
       and "Runs by itself when you open the file and when you edit it." in s_both
       and "New functions: TAXED, sortByDate." in s_both
       and len(s_both) <= 300,
       "change summary with both triggers and functions: %s" % s_both)

    # Pre-flight local checks
    ok(scripts_mod.script_add_check("Budget", "hi", "function f() {}")["code"] == "bad_input",
       "script_add_check refuses too-short what")
    ok(scripts_mod.script_add_check("Budget", "line1\nline2", "function f() {}")["code"] == "bad_input",
       "script_add_check refuses multiline what")
    ok(scripts_mod.script_add_check("Budget", "Fetch data from web", "function f() { UrlFetchApp.fetch('x'); }")["code"] == "bad_code",
       "script_add_check refuses banned code with bad_code")
    ok(scripts_mod.script_add_check("Unknown", "Add a TAXED formula", "function TAXED(x) { return x; }")["code"] == "not_found",
       "script_add_check refuses unknown file with not_found")
    ok(scripts_mod.script_add_check("dup", "Add a TAXED formula", "function TAXED(x) { return x; }")["code"] == "ambiguous_file",
       "script_add_check refuses ambiguous title")
    ok(scripts_mod.script_add_check("Budget", "Add a TAXED formula", "function TAXED(x) { return x; }") is None,
       "script_add_check accepts valid add")
    ok(scripts_mod.script_change_check("Budget", "Change formula", "function TAXED(x) { return x; }")["code"] == "no_script",
       "script_change_check refuses file with no script yet")
finally:
    for name, fn in orig_kit.items():
        if fn is None:
            delattr(kit, name)
        else:
            setattr(kit, name, fn)

shutil.rmtree(TMP, ignore_errors=True)
print("\n%d checks, %d failed" % (CHECKS, len(FAILED)))
if FAILED:
    for f in FAILED:
        print("FAILED:", f)
    sys.exit(1)
print("scripts connector unit tests OK")
