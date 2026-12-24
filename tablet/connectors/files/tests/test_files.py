"""Unit tests for the Google Files connector (tablet/connectors/files/).

Throwaway RIVIA_DIR and temp token file; never touches ~/rivia, ~/.rivia or Google.
    python tablet/connectors/files/tests/test_files.py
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

import rivia_connectors as connectors  # noqa: E402

_spec = importlib.util.spec_from_file_location("files_connector_unit", os.path.join(CONNECTOR_DIR, "files_connector.py"))
files_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(files_mod)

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


# 1. Manifest & AST allow-list
manifest = json.load(open(os.path.join(CONNECTOR_DIR, "manifest.json"), encoding="utf-8"))
norm = connectors.validate_manifest(manifest, CONNECTOR_DIR)
ok(norm["name"] == "files" and norm["google_scopes"] == [], "manifest validates with empty google_scopes")
connectors.check_connector_imports(CONNECTOR_DIR)
ok(True, "files_connector.py passes AST allow-list")

# 2. Formula checker unit tests
for safe in (
    "=SUM(A1:A10)",
    "=AVERAGE(B2:B9)",
    "=A1+B1*2",
    '=IF(A1>0, "IMAGE ok", "no")',
    '=HYPERLINK("https://docs.google.com/document/d/abc", "Open")',
    "plain text IMPORTHTML(1)",
    "+1 555 010 0199",
    "- bread (2)",
    "@home (evenings)",
    "+A1*2",
):
    ok(files_mod._check_sheet_formula(safe) is None, "allows safe value %r" % safe)

for unsafe in (
    '=IMPORTHTML("https://x", "table", 1)',
    '=IMPORTDATA("https://x")',
    # A "+" at the start makes a formula too: Google Sheets stored "+SUM(1,2)" as "=SUM(1,2)" (tried Dec 24 2026).
    '+IMPORTDATA("https://x")',
    ' +IF(A1>0, IMPORTRANGE("x", "A1"), 1)',
    '+HYPERLINK(A1)',
    '-IMAGE("https://x")',
    '@IMPORTXML("https://x", "//a")',
    '=IMPORTRANGE("id", "A1")',
    '=IMPORTXML("https://x", "//a")',
    '=IMPORTFEED("https://x")',
    '=IMAGE("https://x/a.png")',
    '=WEBSERVICE("https://x")',
    '=IF(1=1, WEBSERVICE("https://x"), 0)',
    '=HYPERLINK("http://example.com", "Bad")',
    '=HYPERLINK("javascript:alert(1)", "Bad")',
    '=HYPERLINK(A1, "Bad")',
):
    ok(files_mod._check_sheet_formula(unsafe) is not None, "refuses unsafe formula %r" % unsafe)

# 3. Card summary formatting
ok("Create Google Doc" in files_mod.file_create_summary("doc", "Notes", "Para 1\n\nPara 2")
   and "2 paragraphs" in files_mod.file_create_summary("doc", "Notes", "Para 1\n\nPara 2"),
   "doc create summary counts paragraphs")
ok("12 rows" in files_mod.file_create_summary("sheet", "Budget", [[i] for i in range(12)]),
   "sheet create summary counts rows")
ok("3 slides" in files_mod.file_create_summary("slides", "Deck", [{"title": "A"}, {"title": "B"}, {"title": "C"}]),
   "slides create summary counts slides")
ok("Replace paragraph 2" in files_mod._describe_edit_op("doc", {"op": "replace_paragraph", "index": 2, "text": "x"}),
   "doc edit op describes replace_paragraph")
ok("Add 12 rows" in files_mod._describe_edit_op("sheet", {"op": "append_rows", "rows": [[i] for i in range(12)]}),
   "sheet edit op describes append_rows")

shutil.rmtree(TMP, ignore_errors=True)
print("\n%d checks, %d failed" % (CHECKS, len(FAILED)))
if FAILED:
    for f in FAILED:
        print("FAILED:", f)
    sys.exit(1)
print("files connector unit tests OK")
