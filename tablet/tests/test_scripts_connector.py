"""T254: Small Google Apps Scripts inside files Rivia made — guard + connector end-to-end tests.

Covers:
  1. Core guard `core/rivia_google_scripts.py` (`check_call`, `script_manifest`, `code_problem`, `find_own_file`):
     each allowed request shape (POST /v1/projects, GET /v1/projects/{id}/content, PUT /v1/projects/{id}/content)
     and 15+ refused ones (foreign file, foreign script id, extra key, extra scope, cross-kind scope,
     changed urlFetchWhitelist, third file, deployments, versions, processes, metrics, scripts.run,
     missing parentId, query params, percent sign, other host, bad methods, GET with body, installed=False),
     verifying zero network calls on every refusal.
  2. Every banned JavaScript word (all 25 + `this[`), including in comments and string literals,
     >20,000 chars, and missing top-level function.
  3. Card text (`summary_fn`, <= 300 chars) for a menu script, an onEdit script, a formula script,
     combined triggers, and scripts_change; no raw code body on cards.
  4. Full end-to-end path through a fake script.googleapis.com: locked until unlocked, Confirm card,
     tap, result, reload notice + link, scripts_list, scripts_read (fenced as outside text, marks taint),
     scripts_change after read (carries taint prefix on card).
  5. Every failure case: his_switch_off, api_not_enabled, needs_google_permission, not_found,
     has_script, no_script, bad_code, clash (zero PUTs, returns current code, counts as seen),
     read_first (zero PUTs, returns current code, counts as seen), empty project recovery
     (reuses same scriptId on next scripts_add without making a second project), and 404 gone project
     (forgets it in scripts.db and says so).
  6. No token or script code in any log (today.db, core.db).

Throwaway RIVIA_DIR, HOME and fake script.googleapis.com; never touches ~/rivia, ~/.rivia or Google.
    python tests/test_scripts_connector.py
"""
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
import urllib.parse

TMP = tempfile.mkdtemp()
DOT = os.path.join(TMP, "dot")
os.makedirs(DOT, mode=0o700)
RIVIA_DIR = os.path.join(TMP, "rivia")
os.makedirs(os.path.join(RIVIA_DIR, "logs"), exist_ok=True)
os.makedirs(os.path.join(RIVIA_DIR, "state"), exist_ok=True)
TOKEN_FILE = os.path.join(DOT, "google_token.json")

os.environ.update(
    HOME=TMP,
    RIVIA_DIR=RIVIA_DIR,
    RIVIA_HOME=RIVIA_DIR,
    RIVIA_DOTDIR=DOT,
    RIVIA_DB=os.path.join(TMP, "auth.db"),
    RIVIA_ADMIN_TOKEN_PATH=os.path.join(DOT, "admin.token"),
    RIVIA_GOOGLE_TOKEN_PATH=TOKEN_FILE,
    RIVIA_SIGNIN_CHECK="0",
    RIVIA_BODY_COLLECTOR="0",
    RIVIA_DREAM="0",
    RIVIA_CONNECTORS="1",
)
for _k in ("RIVIA_CONNECTORS_DIR", "RIVIA_APPS_DIR", "RIVIA_TRUST_KILL"):
    os.environ.pop(_k, None)

import _paths  # noqa: E402
_paths.add_code_to_path()

import rivia_appkit as kit  # noqa: E402
import rivia_connector_settings as csettings  # noqa: E402
import rivia_connectors as connectors  # noqa: E402
import rivia_google as google  # noqa: E402
import rivia_google_scripts as scripts_guard  # noqa: E402
import rivia_registry as reg  # noqa: E402
import rivia_taint as taint  # noqa: E402
import rivia_toggles as toggles  # noqa: E402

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


FAKE_ACCESS = "ya29.fake-scripts-access-secret-4411"
FAKE_REFRESH = "1//fake-scripts-refresh-secret-5522"
SCOPE_SCRIPT = scripts_guard.SCOPE_SCRIPT_PROJECTS
SCOPE_CAL_R = google.SCOPE_READ
SCOPE_DRIVE_FILE = google.SCOPE_DRIVE_FILE


def save_fake_tokens(scopes):
    google.save_tokens({
        "refresh_token": FAKE_REFRESH,
        "access_token": FAKE_ACCESS,
        "expiry": int(time.time()) + 3600,
        "scope": " ".join(scopes),
        "token_type": "Bearer",
    })


def seed_files_db(records):
    """Create files.db in temp RIVIA_DIR/connectors/files/ simulating files Rivia created."""
    con = kit.open_db("files", "files.db")
    try:
        con.executescript(
            "create table if not exists files("
            "id text primary key, "
            "kind text not null check (kind in ('doc', 'sheet', 'slides')), "
            "title text not null, "
            "web_link text not null default '', "
            "created_at real not null, "
            "updated_at real not null, "
            "chat_id text not null default ''"
            ");"
        )
        now_ts = time.time()
        for fid, kind, title, link in records:
            con.execute(
                "insert or replace into files(id, kind, title, web_link, created_at, updated_at, chat_id) "
                "values (?, ?, ?, ?, ?, ?, '')",
                (fid, kind, title, link, now_ts, now_ts),
            )
    finally:
        con.close()


# ---------- Fake script.googleapis.com ----------

class FakeAppsScript:
    """In-memory fake for script.googleapis.com matching Google's real response and error shapes."""

    def __init__(self):
        self.calls = []
        self.seq = 0
        self.projects = {}   # scriptId -> {"title", "parentId", "createTime", "files": [...]}
        self.next_error = None  # optional (status, error_dict) or {"verb": ..., "status": ..., "error": ...}
        self.errors = []        # the next answers, one after the other

    def _next_id(self):
        self.seq += 1
        return "AKfycb_rivia_script_%04d" % self.seq

    def _with_function_set(self, files):
        out = []
        for f in files:
            item = dict(f)
            if item.get("type") == "SERVER_JS":
                fns = scripts_guard.describe_code(item.get("source") or "")["names"]
                item["functionSet"] = {"values": [{"name": name} for name in fns]}
            out.append(item)
        return out

    def __call__(self, method, url, headers, data, connect_timeout, read_timeout):
        body = json.loads(data.decode()) if data else None
        self.calls.append((method, url, body))
        u = urllib.parse.urlsplit(url)
        host = u.hostname
        path = u.path

        if self.errors:
            st_e, payload_e = self.errors.pop(0)
            return st_e, {}, json.dumps(payload_e).encode()
        if self.next_error is not None:
            ne = self.next_error
            if isinstance(ne, dict):
                if ne.get("verb") in (None, method):
                    self.next_error = None
                    return ne["status"], {}, json.dumps(ne["payload"]).encode()
            else:
                st_e, payload_e = ne
                self.next_error = None
                return st_e, {}, json.dumps(payload_e).encode()

        if host != "script.googleapis.com":
            return 404, {}, json.dumps({"error": {"code": 404, "message": "wrong host", "status": "NOT_FOUND"}}).encode()

        parts = path.split("/")[1:]
        if method == "POST" and parts == ["v1", "projects"]:
            sid = self._next_id()
            title = (body or {}).get("title", "Untitled")
            parent_id = (body or {}).get("parentId", "")
            ctime = "2026-12-24T12:00:00Z"
            default_manifest = json.dumps({"timeZone": "America/New_York", "exceptionLogging": "STACKDRIVER", "runtimeVersion": "V8"})
            # Real Google Apps Script API: a brand-new project contains ONLY appsscript.json.
            self.projects[sid] = {
                "scriptId": sid,
                "title": title,
                "parentId": parent_id,
                "createTime": ctime,
                "files": [{"name": "appsscript", "type": "JSON", "source": default_manifest}],
            }
            return 200, {}, json.dumps({
                "scriptId": sid,
                "title": title,
                "parentId": parent_id,
                "createTime": ctime,
            }).encode()

        if len(parts) == 4 and parts[0] == "v1" and parts[1] == "projects" and parts[3] == "content":
            sid = parts[2]
            proj = self.projects.get(sid)
            if proj is None:
                return 404, {}, json.dumps({
                    "error": {"code": 404, "message": "Requested entity was not found.", "status": "NOT_FOUND"}
                }).encode()
            if method == "GET":
                return 200, {}, json.dumps({
                    "scriptId": sid,
                    "files": self._with_function_set(proj["files"]),
                }).encode()
            if method == "PUT":
                proj["files"] = [dict(f) for f in ((body or {}).get("files") or [])]
                return 200, {}, json.dumps({
                    "scriptId": sid,
                    "files": self._with_function_set(proj["files"]),
                }).encode()

        return 400, {}, json.dumps({
            "error": {"code": 400, "message": "Unhandled script endpoint", "status": "INVALID_ARGUMENT"}
        }).encode()


FAKE = FakeAppsScript()
ORIG_HTTP = google.CONNECTOR_HTTP
google.CONNECTOR_HTTP = FAKE

try:
    save_fake_tokens([SCOPE_CAL_R, SCOPE_DRIVE_FILE, SCOPE_SCRIPT])

    SHEET_ID = "sheet_rivia_1001"
    DOC_ID = "doc_rivia_1002"
    SLIDES_ID = "slides_rivia_1003"
    EMPTY_SHEET_ID = "sheet_rivia_1004"
    DUP_ID_1 = "doc_rivia_dup1"
    DUP_ID_2 = "sheet_rivia_dup2"
    FOREIGN_FILE_ID = "foreign_drive_file_9999"
    FOREIGN_SCRIPT_ID = "AKfycb_foreign_script_9999"

    seed_files_db([
        (SHEET_ID, "sheet", "Budget", "https://docs.google.com/spreadsheets/d/%s/edit" % SHEET_ID),
        (DOC_ID, "doc", "Notes", "https://docs.google.com/document/d/%s/edit" % DOC_ID),
        (SLIDES_ID, "slides", "Weekly Deck", "https://docs.google.com/presentation/d/%s/edit" % SLIDES_ID),
        (EMPTY_SHEET_ID, "sheet", "Tracker", "https://docs.google.com/spreadsheets/d/%s/edit" % EMPTY_SHEET_ID),
        (DUP_ID_1, "doc", "Shared Title", ""),
        (DUP_ID_2, "sheet", "Shared Title", ""),
    ])

    # =========================================================================
    print("1. Connector load, tools, find_own_file, locked until unlocked")
    # =========================================================================
    scripts_folder = os.path.join(str(_paths.CODE), "connectors", "scripts")
    connectors.check_connector_imports(scripts_folder)
    ok(True, "connectors/scripts passes the loader's import check")

    loaded = {r["name"]: r for r in connectors.load_all()}
    ok("scripts" in loaded and loaded["scripts"]["ok"] is True, "scripts connector loads cleanly: %s" % loaded.get("scripts"))
    ok(connectors.connector_google_scopes("scripts") == [SCOPE_SCRIPT],
       "scripts declares only script.projects scope")
    tool_names = set(loaded["scripts"]["tools"])
    ok(tool_names == {"scripts_list", "scripts_read", "scripts_add", "scripts_change"},
       "exactly 4 tools registered (no delete, run, publish, or schedule): %s" % sorted(tool_names))

    # find_own_file tests
    ok((scripts_guard.find_own_file(SHEET_ID) or {}).get("title") == "Budget", "find_own_file resolves exact id")
    ok((scripts_guard.find_own_file("budget") or {}).get("id") == SHEET_ID, "find_own_file resolves case-insensitive title")
    amb = scripts_guard.find_own_file("shared title")
    ok(isinstance(amb, dict) and len(amb.get("ambiguous") or []) == 2, "find_own_file returns ambiguous list on duplicate titles")
    ok(scripts_guard.find_own_file(FOREIGN_FILE_ID) is None, "find_own_file returns None for foreign file")

    # Locked until unlocked
    toggles.set_switch("connector.scripts", True, door="app_button", note="test")
    ok(reg.call_tool_guarded("scripts_add", {"file": "Budget", "what": "Add TAXED formula", "code": "function TAXED(x){return x;}"})
       == {"ok": False, "code": "locked"},
       "scripts_add starts locked until unlocked")
    ok(reg.call_tool_guarded("scripts_change", {"file": "Budget", "what": "Change TAXED formula", "code": "function TAXED(x){return x;}"})
       == {"ok": False, "code": "locked"},
       "scripts_change starts locked until unlocked")

    csettings.set_unlocked("scripts", "scripts_add", True, door="app_button", note="test")
    csettings.set_unlocked("scripts", "scripts_change", True, door="app_button", note="test")
    ok(connectors._tool_mode("scripts_add") == 1 and connectors._tool_mode("scripts_change") == 1,
       "after unlock, acting tools start at mode 1 (Confirm card)")

    # Always a card: even with the level "always", a script waits for his tap.
    import rivia_action_gate as gate
    import rivia_skills as skills
    ok(skills.hard("tool:scripts_add") and skills.hard("tool:scripts_change"), "both script tools ask every time (not on the reviewed list)")
    gate.set_tool("scripts_add", "always", door="app_button")
    lvl = reg.call_tool_guarded("scripts_add", {"file": "Budget", "what": "Add a TAXED formula", "code": "function TAXED(x){return x;}"})
    ok(lvl.get("status") == "needs_confirm", "with the level set to always it still shows a card: %s" % lvl.get("status"))
    # T261/T264: after Cancel she looked into the file ("Is it in there now?") and said the card was still waiting.
    look = reg.call_tool_guarded("scripts_read", {"file": "Budget"})
    ok("card" in look.get("last_card", "") and "waiting for his tap" in look["last_card"] and "Add a script" in look["last_card"], "while a card waits, looking says so: %s" % look.get("last_card"))
    connectors.decide_pending(lvl["confirm_id"], "decline", door="app_button")
    look = reg.call_tool_guarded("scripts_read", {"file": "Budget"})
    ok("tapped Cancel" in look.get("last_card", "") and "no card is waiting" in look["last_card"], "after Cancel, looking says that nothing waits any more: %s" % look.get("last_card"))
    ok("last_card" not in reg.call_tool_guarded("files_list", {}), "another connector's cards aren't mentioned")
    late = connectors._last_card("scripts", now=time.time() + 31 * 60)
    ok(late is None, "half an hour later it's old news: %s" % late)
    gate.set_tool("scripts_add", "default", door="app_button")

    def confirm_tool(tool, args):
        card = reg.call_tool_guarded(tool, args)
        ok(card.get("ok") is True and card.get("status") == "needs_confirm" and card.get("confirm_id"),
           "%s shows Confirm card: %s" % (tool, card.get("summary") or card.get("msg")))
        st, rep = connectors.decide_pending(card["confirm_id"], "confirm", door="app_button")
        return card, st, rep

    # =========================================================================
    print("2. Main path: add (formula, menu, onEdit), cards, list, read, change")
    # =========================================================================
    SECRET_CODE_1 = "SecretTaxFormulaMarker_1199"
    SECRET_CODE_2 = "SecretMenuCodeMarker_2288"
    SECRET_CODE_3 = "SecretOnEditCodeMarker_3377"

    formula_code = (
        "function TAXED(price) {\n"
        "  // " + SECRET_CODE_1 + "\n"
        "  return price * 1.07;\n"
        "}\n"
    )
    menu_code = (
        "function onOpen() {\n"
        "  // " + SECRET_CODE_2 + "\n"
        "  DocumentApp.getUi().createMenu('Tools').addItem('Clean', 'cleanDoc').addToUi();\n"
        "}\n"
        "function cleanDoc() {\n"
        "  return DocumentApp.getActiveDocument().getName();\n"
        "}\n"
    )
    onedit_code = "function onEdit(e) { return e; }"
    slides_code = (
        "function onOpen() {\n"
        "  // " + SECRET_CODE_3 + "\n"
        "  SlidesApp.getUi().createMenu('Deck').addItem('Count', 'countSlides').addToUi();\n"
        "}\n"
        "function countSlides() {\n"
        "  SlidesApp.getUi().alert('Slides: ' + SlidesApp.getActivePresentation().getSlides().length);\n"
        "}\n"
    )

    # Formula script on Sheet
    card_f, st_f, rep_f = confirm_tool("scripts_add", {
        "file": "Budget",
        "what": "Add a TAXED formula for sales tax",
        "code": formula_code,
        "chat_id": "chat_77",
    })
    ok(st_f == 200 and rep_f["state"] == "confirmed", "Sheet formula scripts_add confirmed: %s" % rep_f)
    ok(card_f["summary"].startswith('Add a script to Google Sheet "Budget": Add a TAXED formula for sales tax.')
       and "Runs by itself" not in card_f["summary"]
       and "New functions: TAXED." in card_f["summary"]
       and card_f["summary"].endswith("It can't reach anything outside this file.")
       and SECRET_CODE_1 not in card_f["summary"]
       and len(card_f["summary"]) <= 300,
       "formula card matches spec and hides code: %s" % card_f["summary"])

    # Menu script on Doc
    card_m, st_m, rep_m = confirm_tool("scripts_add", {
        "file": DOC_ID,
        "what": "Add a Tools menu to clean the doc",
        "code": menu_code,
    })
    ok(st_m == 200 and rep_m["state"] == "confirmed", "Doc menu scripts_add confirmed: %s" % rep_m)
    ok(card_m["summary"].startswith('Add a script to Google Doc "Notes":')
       and "Runs by itself when you open the file." in card_m["summary"]
       and "New functions: cleanDoc." in card_m["summary"]
       and card_m["summary"].endswith("It can't reach anything outside this file.")
       and SECRET_CODE_2 not in card_m["summary"]
       and len(card_m["summary"]) <= 300,
       "menu card matches spec: %s" % card_m["summary"])

    # onEdit: Google starts it in Sheets only, so in Slides he never gets a card for it.
    never = reg.call_tool_guarded("scripts_add", {"file": "Weekly Deck", "what": "Log edits in the active deck", "code": onedit_code})
    ok(never.get("code") == "bad_code" and "only in Sheets" in never.get("msg", "") and not never.get("confirm_id"), "no card for onEdit in Slides: %s" % never.get("msg"))
    ok("Runs by itself when you edit it." in sys.modules["rivia_connector_scripts"].script_add_summary("Budget", "Log edits", onedit_code), "in a Sheet the card says when it runs")

    # Menu script on Slides
    card_e, st_e, rep_e = confirm_tool("scripts_add", {
        "file": "Weekly Deck",
        "what": "Count the slides from a menu",
        "code": slides_code,
    })
    ok(st_e == 200 and rep_e["state"] == "confirmed", "Slides menu scripts_add confirmed: %s" % rep_e)
    ok(card_e["summary"].startswith('Add a script to Google Slides "Weekly Deck":')
       and "The first time you use its menu, Google asks for your permission." in card_e["summary"]
       and "New functions: countSlides." in card_e["summary"]
       and card_e["summary"].endswith("It can't reach anything outside this file.")
       and SECRET_CODE_3 not in card_e["summary"]
       and len(card_e["summary"]) <= 300,
       "Slides card matches spec: %s" % card_e["summary"])

    # scripts_list
    lst = reg.call_tool_guarded("scripts_list", {})
    ok(lst["ok"] is True and lst["count"] == 3, "scripts_list returns all 3 scripts: %s" % lst.get("count"))
    by_fid = {s["file_id"]: s for s in lst["scripts"]}
    ok(by_fid[SHEET_ID]["title"] == "Budget" and by_fid[SHEET_ID]["kind"] == "sheet"
       and by_fid[SHEET_ID]["state"] == "ready" and by_fid[SHEET_ID]["chat_id"] == "chat_77"
       and "spreadsheets/d/" in by_fid[SHEET_ID]["link"] and bool(by_fid[SHEET_ID]["when"]),
       "scripts_list entry has title, kind, link, what, state, when")
    sheet_script_id = by_fid[SHEET_ID]["script_id"]
    doc_script_id = by_fid[DOC_ID]["script_id"]
    slides_script_id = by_fid[SLIDES_ID]["script_id"]

    # Direct check of success reply fields (link + reload message) via module call
    mod_scripts = sys.modules["rivia_connector_scripts"]

    # =========================================================================
    print("3. read_first, scripts_read (fenced + taint), scripts_change, and clash")
    # =========================================================================
    # She last had this code in front of her more than half an hour ago (another chat, say): scripts_change must hand her the
    # current code first and write nothing, or she would replace his script with the part she happens to think of.
    con_old = kit.open_db("scripts", "scripts.db")
    con_old.execute("update scripts set seen_at = seen_at - 1860 where file_id = ?", (SHEET_ID,))
    con_old.close()
    cv_s = connectors._CURRENT_CONNECTOR.set("scripts")
    cv_k = connectors._CURRENT_KIND.set("acts")
    try:
        puts_before = sum(1 for m, u, _ in FAKE.calls if m == "PUT")
        rf = mod_scripts.script_change("Budget", "Change tax rate to 8 percent", "function TAXED(p) { return p * 1.08; }")
        puts_after = sum(1 for m, u, _ in FAKE.calls if m == "PUT")
        ok(rf["ok"] is False and rf["code"] == "read_first" and puts_after == puts_before
           and rf.get("untrusted") is True and rf.get("source") == "scripts"
           and "outside text" in (rf.get("outside_text_notice") or "").lower()
           and SECRET_CODE_1 in ((rf.get("latest") or {}).get("code") or ""),
           "scripts_change long after she last saw the code: read_first, zero PUTs, returns fenced current code")

        # read_first counted as seen, so now a second script_change with no outside edit works
        chg_ok = mod_scripts.script_change("Budget", "Change tax rate to 8 percent", "function TAXED(p) { return p * 1.08; }")
        ok(chg_ok["ok"] is True
           and "spreadsheets/d/" in chg_ok.get("link", "")
           and chg_ok.get("tap_note") == "Ready for a cell, like =TAXED(...). Ask me to put it in, and I'll check what it shows.",
           "scripts_change succeeds after read_first counted as seen, returns link + reload notice")
    finally:
        connectors._CURRENT_KIND.reset(cv_k)
        connectors._CURRENT_CONNECTOR.reset(cv_s)

    # scripts_read through guarded door: returns code fenced as outside text, marks taint, stores seen_hash
    taint.clear()
    rd = reg.call_tool_guarded("scripts_read", {"file": "Notes"})
    ok(rd["ok"] is True and rd["untrusted"] is True and rd["source"] == "scripts"
       and "outside text" in rd["outside_text_notice"].lower()
       and taint.is_tainted()
       and rd["what"] == "Add a Tools menu to clean the doc"
       and rd["runs_when"] == ["when you open the file"]
       and rd["names"] == ["onOpen", "cleanDoc"]
       and SECRET_CODE_2 in rd["code"],
       "scripts_read returns fenced code, what, runs_when, names, and marks taint")

    # scripts_change through full card -> tap flow after scripts_read (tainted card!)
    updated_doc_code = (
        "function onOpen() {\n"
        "  DocumentApp.getUi().createMenu('Tools').addItem('Clean', 'cleanDoc').addItem('Count', 'countWords').addToUi();\n"
        "}\n"
        "function countWords() { return 1; }\n"
        "function cleanDoc() { return 'ok'; }\n"
    )
    card_ch, st_ch, rep_ch = confirm_tool("scripts_change", {
        "file": "Notes",
        "what": "Add a word count to the Tools menu",
        "code": updated_doc_code,
    })
    ok(st_ch == 200 and rep_ch["state"] == "confirmed", "scripts_change confirmed: %s" % rep_ch)
    ok("(after reading outside text)" in card_ch["summary"]
       and 'Change the script in Google Doc "Notes":' in card_ch["summary"]
       and "Runs by itself when you open the file." in card_ch["summary"]
       and "New functions: countWords, cleanDoc." in card_ch["summary"],
       "scripts_change card after scripts_read carries taint prefix and Change wording: %s" % card_ch["summary"])

    # Clash: someone edits the script directly in Google after Rivia's last seen version
    FAKE.projects[doc_script_id]["files"][1]["source"] = "function onOpen() { /* edited externally */ }\n"
    cv_s = connectors._CURRENT_CONNECTOR.set("scripts")
    cv_k = connectors._CURRENT_KIND.set("acts")
    try:
        puts_before = sum(1 for m, u, _ in FAKE.calls if m == "PUT")
        cl = mod_scripts.script_change("Notes", "Overwrite with new code", "function onOpen() { return 2; }")
        puts_after = sum(1 for m, u, _ in FAKE.calls if m == "PUT")
        ok(cl["ok"] is False and cl["code"] == "clash" and puts_after == puts_before
           and cl.get("untrusted") is True and cl.get("source") == "scripts"
           and "outside text" in (cl.get("outside_text_notice") or "").lower()
           and "edited externally" in ((cl.get("latest") or {}).get("code") or ""),
           "clash sends zero PUTs and returns fenced current code")
        # Clash counts as seen, so retrying immediately without external change succeeds
        cl_retry = mod_scripts.script_change("Notes", "Apply change after checking", "function onOpen() { return 2; }")
        ok(cl_retry["ok"] is True, "after clash counts as seen, next scripts_change succeeds")
    finally:
        connectors._CURRENT_KIND.reset(cv_k)
        connectors._CURRENT_CONNECTOR.reset(cv_s)

    # =========================================================================
    print("4. Guard check_call: all allowed shapes + 16 refused shapes (zero HTTP on refusals)")
    # =========================================================================
    cv_s = connectors._CURRENT_CONNECTOR.set("scripts")
    cv_k = connectors._CURRENT_KIND.set("acts")
    try:
        # Allowed calls (direct + via connector_api_request)
        valid_sheet_body = {
            "files": [
                {"name": "appsscript", "type": "JSON", "source": json.dumps(scripts_guard.script_manifest("sheet"))},
                {"name": "Code", "type": "SERVER_JS", "source": "function TAXED(x) { return x * 1.05; }"},
            ]
        }
        valid_doc_body = {
            "files": [
                {"name": "appsscript", "type": "JSON", "source": json.dumps(scripts_guard.script_manifest("doc"))},
                {"name": "Code", "type": "SERVER_JS", "source": "function helper() { return 1; }"},
            ]
        }
        valid_slides_body = {
            "files": [
                {"name": "appsscript", "type": "JSON", "source": json.dumps(scripts_guard.script_manifest("slides"))},
                {"name": "Code", "type": "SERVER_JS", "source": "function onEdit(e) { return e; }"},
            ]
        }
        for label, verb, url, body in (
            ("POST /v1/projects (sheet)", "POST", "https://script.googleapis.com/v1/projects", {"title": "Test", "parentId": SHEET_ID}),
            ("GET /v1/projects/{sid}/content", "GET", "https://script.googleapis.com/v1/projects/%s/content" % sheet_script_id, None),
            ("PUT /v1/projects/{sid}/content (sheet)", "PUT", "https://script.googleapis.com/v1/projects/%s/content" % sheet_script_id, valid_sheet_body),
            ("PUT /v1/projects/{sid}/content (doc)", "PUT", "https://script.googleapis.com/v1/projects/%s/content" % doc_script_id, valid_doc_body),
            ("PUT /v1/projects/{sid}/content (slides)", "PUT", "https://script.googleapis.com/v1/projects/%s/content" % slides_script_id, valid_slides_body),
        ):
            res_chk = scripts_guard.check_call(verb, url, None, body, installed=True)
            ok(res_chk == (None, None), "check_call allows %s (got %s)" % (label, res_chk))

        # Refused calls: each tested both via check_call AND via google.connector_api_request (zero HTTP calls!)
        extra_scope_manifest = scripts_guard.script_manifest("sheet")
        extra_scope_manifest["oauthScopes"].append("https://www.googleapis.com/auth/gmail.readonly")
        bad_wl_manifest = scripts_guard.script_manifest("sheet")
        bad_wl_manifest["urlFetchWhitelist"] = ["https://evil.example/"]
        wrong_kind_manifest = scripts_guard.script_manifest("doc")

        refused_cases = [
            ("foreign file", "POST", "https://script.googleapis.com/v1/projects", None,
             {"title": "X", "parentId": FOREIGN_FILE_ID}, "unknown_file_id"),
            ("foreign script id (GET)", "GET", "https://script.googleapis.com/v1/projects/%s/content" % FOREIGN_SCRIPT_ID, None,
             None, "unknown_script_id"),
            ("foreign script id (PUT)", "PUT", "https://script.googleapis.com/v1/projects/%s/content" % FOREIGN_SCRIPT_ID, None,
             valid_sheet_body, "unknown_script_id"),
            ("extra key on POST", "POST", "https://script.googleapis.com/v1/projects", None,
             {"title": "X", "parentId": SHEET_ID, "extra": True}, "bad_body"),
            ("missing parentId", "POST", "https://script.googleapis.com/v1/projects", None,
             {"title": "Standalone"}, "bad_body"),
            ("extra key on PUT", "PUT", "https://script.googleapis.com/v1/projects/%s/content" % sheet_script_id, None,
             {"files": valid_sheet_body["files"], "extra": 1}, "bad_body"),
            ("extra scope", "PUT", "https://script.googleapis.com/v1/projects/%s/content" % sheet_script_id, None,
             {"files": [
                 {"name": "appsscript", "type": "JSON", "source": json.dumps(extra_scope_manifest)},
                 {"name": "Code", "type": "SERVER_JS", "source": "function f() {}"},
             ]}, "bad_body"),
            ("cross-kind scope", "PUT", "https://script.googleapis.com/v1/projects/%s/content" % sheet_script_id, None,
             {"files": [
                 {"name": "appsscript", "type": "JSON", "source": json.dumps(wrong_kind_manifest)},
                 {"name": "Code", "type": "SERVER_JS", "source": "function f() {}"},
             ]}, "bad_body"),
            ("changed address list", "PUT", "https://script.googleapis.com/v1/projects/%s/content" % sheet_script_id, None,
             {"files": [
                 {"name": "appsscript", "type": "JSON", "source": json.dumps(bad_wl_manifest)},
                 {"name": "Code", "type": "SERVER_JS", "source": "function f() {}"},
             ]}, "bad_body"),
            ("third file", "PUT", "https://script.googleapis.com/v1/projects/%s/content" % sheet_script_id, None,
             {"files": [
                 {"name": "appsscript", "type": "JSON", "source": json.dumps(scripts_guard.script_manifest("sheet"))},
                 {"name": "Code", "type": "SERVER_JS", "source": "function f() {}"},
                 {"name": "Extra", "type": "SERVER_JS", "source": "function g() {}"},
             ]}, "bad_body"),
            ("deployments", "POST", "https://script.googleapis.com/v1/projects/%s/deployments" % sheet_script_id, None,
             {"versionNumber": 1}, "bad_url"),
            ("versions", "POST", "https://script.googleapis.com/v1/projects/%s/versions" % sheet_script_id, None,
             {}, "bad_url"),
            ("processes", "GET", "https://script.googleapis.com/v1/processes", None, None, "bad_url"),
            ("metrics", "GET", "https://script.googleapis.com/v1/projects/%s/metrics" % sheet_script_id, None, None, "bad_url"),
            ("scripts.run", "POST", "https://script.googleapis.com/v1/scripts/%s:run" % sheet_script_id, None,
             {"function": "TAXED"}, "bad_url"),
            ("query in URL", "GET", "https://script.googleapis.com/v1/projects/%s/content?fields=files" % sheet_script_id, None,
             None, "bad_url"),
            ("query in params", "GET", "https://script.googleapis.com/v1/projects/%s/content" % sheet_script_id, {"fields": "files"},
             None, "bad_url"),
            ("percent sign", "GET", "https://script.googleapis.com/v1/projects/%s%%2Fcontent" % sheet_script_id, None,
             None, "bad_url"),
            ("other host", "GET", "https://www.googleapis.com/v1/projects/%s/content" % sheet_script_id, None,
             None, "bad_url"),
            ("bad method DELETE", "DELETE", "https://script.googleapis.com/v1/projects/%s/content" % sheet_script_id, None,
             None, "bad_method"),
            ("GET on /v1/projects", "GET", "https://script.googleapis.com/v1/projects", None, None, "bad_method"),
            ("GET with body", "GET", "https://script.googleapis.com/v1/projects/%s/content" % sheet_script_id, None,
             {"x": 1}, "bad_body"),
        ]
        for label, verb, url, params, body, want_code in refused_cases:
            c_code, _c_msg = scripts_guard.check_call(verb, url, params, body, installed=True)
            n_before = len(FAKE.calls)
            st_r, rep_r = google.connector_api_request("scripts", verb, url, params=params, body=body, scopes=[SCOPE_SCRIPT])
            ok(c_code == want_code and st_r == 0 and rep_r.get("code") == want_code and len(FAKE.calls) == n_before,
               "guard refuses %s with %s before network (got %s / %s)" % (label, want_code, c_code, rep_r.get("code")))

        # installed=False refused with bad_connector
        c_inst, _ = scripts_guard.check_call(
            "POST", "https://script.googleapis.com/v1/projects", None,
            {"title": "X", "parentId": SHEET_ID}, installed=False,
        )
        orig_inst = connectors.is_installed_connector
        connectors.is_installed_connector = lambda n: False
        try:
            n_before = len(FAKE.calls)
            st_ni, rep_ni = google.connector_api_request(
                "scripts", "POST", "https://script.googleapis.com/v1/projects",
                body={"title": "X", "parentId": SHEET_ID}, scopes=[SCOPE_SCRIPT],
            )
            ok(c_inst == "bad_connector" and st_ni == 0 and rep_ni.get("code") == "bad_connector" and len(FAKE.calls) == n_before,
               "installed=False refused with bad_connector before network")
        finally:
            connectors.is_installed_connector = orig_inst

        # =====================================================================
        print("5. The guard stands at the last door too (its rules: test_script_guard.py)")
        # =====================================================================
        def put(js):
            return scripts_guard.check_call(
                "PUT",
                "https://script.googleapis.com/v1/projects/%s/content" % sheet_script_id,
                None,
                {"files": [
                    {"name": "appsscript", "type": "JSON", "source": json.dumps(scripts_guard.script_manifest("sheet"))},
                    {"name": "Code", "type": "SERVER_JS", "source": js},
                ]},
                installed=True,
            )

        for js in ("function f() { UrlFetchApp.fetch('x'); }", "function f() { SpreadsheetApp.getActive().addEditor('a@b.c'); }", "function f() { this['a'](); }", "var x = 1;",
                   "function f() { DocumentApp.getActiveDocument(); }"):
            code_p, msg_p = put(js)
            ok(code_p == "bad_body" and msg_p == scripts_guard.code_problem(js, "sheet") and msg_p, "refused at the last door: %s" % msg_p)
        ok(put("function f() { return SpreadsheetApp.getActiveSheet().getName(); }") == (None, None), "and what is fine goes through")

        # =====================================================================
        print("6. Every failure case, empty-project recovery, and 404 forget")
        # =====================================================================
        # not_found (file she didn't make)
        n_b = len(FAKE.calls)
        ok(mod_scripts.script_add(FOREIGN_FILE_ID, "Add formula", "function f() {}")["code"] == "not_found"
           and len(FAKE.calls) == n_b,
           "not_found for foreign file before network")

        # has_script
        n_b = len(FAKE.calls)
        ok(mod_scripts.script_add("Budget", "Another script", "function f() {}")["code"] == "has_script"
           and len(FAKE.calls) == n_b,
           "has_script when file already has a ready script")

        # no_script
        n_b = len(FAKE.calls)
        ok(mod_scripts.script_read("Tracker")["code"] == "no_script"
           and mod_scripts.script_change("Tracker", "Edit none", "function f() {}")["code"] == "no_script"
           and len(FAKE.calls) == n_b,
           "no_script on read and change before network")

        # bad_code
        n_b = len(FAKE.calls)
        r_bc = mod_scripts.script_add("Tracker", "Call web", "function f() { UrlFetchApp.fetch('https://x'); }")
        ok(r_bc["code"] == "bad_code" and "UrlFetchApp" in r_bc["msg"] and len(FAKE.calls) == n_b,
           "bad_code returns sentence from code_problem before network")

        # his_switch_off
        FAKE.next_error = (403, {
            "error": {
                "code": 403,
                "message": "User has not enabled the Apps Script API. Enable it by visiting https://script.google.com/home/usersettings then retry.",
                "status": "PERMISSION_DENIED",
            }
        })
        r_sw = mod_scripts.script_add("Tracker", "Add helper", "function track() { return 1; }")
        ok(r_sw["code"] == "his_switch_off"
           and r_sw["msg"] == "Google's own switch for scripts is off. Turn it on at script.google.com/home/usersettings, wait a minute, then ask me again.",
           "his_switch_off returns exact plain sentence: %s" % r_sw)

        # api_not_enabled (SERVICE_DISABLED)
        FAKE.next_error = (403, {
            "error": {
                "code": 403,
                "message": "Apps Script API has not been used in project 12345 before or it is disabled.",
                "status": "PERMISSION_DENIED",
                "details": [{"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": "SERVICE_DISABLED"}],
            }
        })
        r_sd = mod_scripts.script_add("Tracker", "Add helper", "function track() { return 1; }")
        ok(r_sd["code"] == "api_not_enabled" and "Apps Script API" in r_sd["msg"],
           "api_not_enabled returns plain sentence: %s" % r_sd)

        # Empty project recovery: POST succeeds, PUT fails -> state="empty"; next scripts_add reuses SAME scriptId!
        FAKE.next_error = {
            "verb": "PUT",
            "status": 500,
            "payload": {"error": {"code": 500, "message": "Internal error", "status": "INTERNAL"}},
        }
        posts_before = sum(1 for m, u, _ in FAKE.calls if m == "POST" and u.endswith("/v1/projects"))
        r_emp = mod_scripts.script_add("Tracker", "Track rows", "function track() { return 1; }")
        posts_mid = sum(1 for m, u, _ in FAKE.calls if m == "POST" and u.endswith("/v1/projects"))
        ok(r_emp["ok"] is False and r_emp.get("state") == "empty" and "empty" in r_emp["msg"].lower()
           and posts_mid == posts_before + 1,
           "PUT failure leaves empty project and says so plainly: %s" % r_emp)
        empty_sid = r_emp["script_id"]
        lst_emp = {s["file_id"]: s for s in mod_scripts.script_list()["scripts"]}
        ok(lst_emp[EMPTY_SHEET_ID]["state"] == "empty" and lst_emp[EMPTY_SHEET_ID]["script_id"] == empty_sid,
           "scripts.db records state='empty' for Tracker")

        # Next scripts_add fills the SAME project without a second POST!
        r_fill = mod_scripts.script_add("Tracker", "Track rows", "function track() { return 42; }")
        posts_after = sum(1 for m, u, _ in FAKE.calls if m == "POST" and u.endswith("/v1/projects"))
        ok(r_fill["ok"] is True and r_fill["script_id"] == empty_sid and r_fill["state"] == "ready"
           and posts_after == posts_mid
           and r_fill["tap_note"].startswith("Ready for a cell, like =track(...)."),
           "next scripts_add fills same empty project without creating a second one")

        # Now and then Google's script service answers 500 when a script is made, above all in the first seconds of a new file (6 of 21 times, Dec 24).
        # Once more, then a plain word: the phone waits 30 seconds at his tap, and one try takes Google 6 to 11.
        BUSY = (500, {"error": {"code": 500, "message": "Internal error encountered.", "status": "INTERNAL"}})
        creates = lambda: sum(1 for m, u, _ in FAKE.calls if m == "POST" and u.endswith("/v1/projects"))  # noqa: E731
        pause, mod_scripts.CREATE_AGAIN_AFTER_S = mod_scripts.CREATE_AGAIN_AFTER_S, 0
        seed_files_db([("fresh_1", "sheet", "Fresh one", "https://docs.google.com/spreadsheets/d/fresh_1/edit"),
                       ("fresh_2", "sheet", "Fresh two", "https://docs.google.com/spreadsheets/d/fresh_2/edit")])
        n_c, FAKE.errors = creates(), [BUSY]
        r = mod_scripts.script_add("Fresh one", "Track rows", "function track() { return 1; }")
        ok(r["ok"] is True and creates() == n_c + 2 and sum(1 for x in FAKE.projects.values() if x["parentId"] == "fresh_1") == 1, "a hiccup of Google's: the second try works, one project: %s" % r)
        n_c, FAKE.errors = creates(), [BUSY, BUSY]
        r = mod_scripts.script_add("Fresh two", "Track rows", "function track() { return 1; }")
        ok(r["ok"] is False and r["code"] == "google_not_ready" and creates() == n_c + 2 and "fresh_2" not in {x["file_id"] for x in mod_scripts.script_list()["scripts"]},
           "twice in a row: nothing is added and nothing is written down: %s" % r)
        ok(r["tap_note"].startswith("Nothing added yet") and "a minute" in r["tap_note"] and len(r["tap_note"]) <= 160, "he reads when to try again: %s" % r["tap_note"])
        clock = [0.0]
        real_mono, mod_scripts.time.monotonic = mod_scripts.time.monotonic, lambda: clock.__setitem__(0, clock[0] + 13) or clock[0]
        try:
            n_c, FAKE.errors = creates(), [BUSY, BUSY]
            r = mod_scripts.script_add("Fresh two", "Track rows", "function track() { return 1; }")
        finally:
            mod_scripts.time.monotonic = real_mono
        ok(r["code"] == "google_not_ready" and creates() == n_c + 1, "when the first try took long there's no time for a second one")
        n_c, FAKE.errors = creates(), [(400, {"error": {"code": 400, "message": "Bad", "status": "INVALID_ARGUMENT"}})]
        r = mod_scripts.script_add("Fresh two", "Track rows", "function track() { return 1; }")
        ok(r["ok"] is False and creates() == n_c + 1, "a real refusal isn't repeated: %s" % r["code"])
        # 50 new scripts a day is Google's limit for one account (reached for real on Dec 24, by our own tests).
        n_c, FAKE.errors = creates(), [(429, {"error": {"code": 429, "message": "Resource has been exhausted (e.g. check quota).", "status": "RESOURCE_EXHAUSTED"}})]
        r = mod_scripts.script_add("Fresh two", "Track rows", "function track() { return 1; }")
        ok(r["ok"] is False and r["code"] == "google_limit" and creates() == n_c + 1 and "tomorrow" in r["tap_note"] and "50" in r["tap_note"] and len(r["tap_note"]) <= 160,
           "the day's limit: he reads that it works again tomorrow: %s" % r["tap_note"])
        mod_scripts.CREATE_AGAIN_AFTER_S = pause

        # Gone project (404 in Google): forget it in scripts.db and say so
        del FAKE.projects[empty_sid]
        r_gone = mod_scripts.script_read("Tracker")
        ok(r_gone["ok"] is False and r_gone["code"] == "not_found" and "removed" in r_gone["msg"].lower(),
           "404 from Google forgets project and says so: %s" % r_gone)
        lst_after_gone = {s["file_id"]: s for s in mod_scripts.script_list()["scripts"]}
        ok(EMPTY_SHEET_ID not in lst_after_gone, "forgotten project is removed from scripts.db")
    finally:
        connectors._CURRENT_KIND.reset(cv_k)
        connectors._CURRENT_CONNECTOR.reset(cv_s)

    # needs_google_permission (when saved token lacks script.projects scope)
    save_fake_tokens([SCOPE_CAL_R, SCOPE_DRIVE_FILE])
    r_np_read = reg.call_tool_guarded("scripts_read", {"file": "Budget"})
    r_np_add = reg.call_tool_guarded("scripts_add", {"file": "Tracker", "what": "Add helper", "code": "function h() {}"})
    ok(r_np_read.get("status") == "needs_google_permission" and r_np_read.get("scopes") == [SCOPE_SCRIPT]
       and r_np_add.get("status") == "needs_google_permission" and r_np_add.get("scopes") == [SCOPE_SCRIPT],
       "missing script.projects scope returns needs_google_permission: %s / %s" % (r_np_read, r_np_add))
    save_fake_tokens([SCOPE_CAL_R, SCOPE_DRIVE_FILE, SCOPE_SCRIPT])

    # =========================================================================
    print("7. Ways out of the file, honest cards, one source for the rules, what she has seen")
    # =========================================================================
    def refused(js):
        return scripts_guard.code_problem("function f(v) { var r = SpreadsheetApp.getActiveRange(); %s }" % js)

    # A sheet's own formulas and pictures can fetch a web address, so a script could send his cells out through them.
    for label, js in (
        ("a picture from a web address", "SpreadsheetApp.getActiveSheet().insertImage(v, 1, 1);"),
        ("a picture in a cell", "SpreadsheetApp.newCellImage().setSourceUrl(v);"),
        ("a picture as a shape's fill", "v.getFill().setPictureFill(v);"),
        ("pictures in place of shapes", "v.replaceAllShapesWithImage(v);"),
        ("a video", "v.insertVideo(v);"),
        ("an IMPORTXML formula", "r.setFormula('=IMPORTXML(A1, B1)');"),
        ("an importdata formula in small letters", "r.setValue('=importdata(A1)');"),
        ("an IMAGE formula", "r.setFormula('=IMAGE (A1)');"),
        ("a WEBSERVICE formula", "r.setFormula('=WEBSERVICE(A1)');"),
        ("a web address", "r.setValue('HTTPS://example.org/?x=' + v);"),
        ("a letter written as a code", "r.setFormula('=\\u0049MPORTXML(A1)');"),
        ("a letter written as a hex code", "r.setFormula('=\\x49MPORTXML(A1)');"),
    ):
        ok(isinstance(refused(js), str), "code_problem refuses %s" % label)
    ok(refused("r.setFormula('=SUM(A1:A9)'); r.setBackground('green'); SpreadsheetApp.getUi().alert('Picture list done');") is None,
       "an ordinary formula, a color and a message box stay allowed: %s" % refused("r.setFormula('=SUM(A1:A9)');"))

    # The card must say when a script runs by itself, however the code writes it down.
    def card_text(js):
        return mod_scripts.script_add_summary("Tracker", "Tidy the cells", js)

    quote_js = "function clean(s) { return s.replace(/[\"']/g, ''); }\nfunction onEdit(e) { e.range.setValue(clean('x')); }"
    ok(scripts_guard.describe_code(quote_js)["names"] == ["clean", "onEdit"],
       "a quote inside a search pattern doesn't hide the functions after it: %s" % scripts_guard.describe_code(quote_js)["names"])
    ok("Runs by itself when you edit it." in card_text(quote_js), "... and the card says it runs by itself: %s" % card_text(quote_js))
    ok("Runs by itself when you edit it." in card_text("function f() {}\nvar onEdit = function (e) { f(); };"),
       "a trigger written as a variable is on the card too: %s" % card_text("function f() {}\nvar onEdit = function (e) { f(); };"))

    cv_s = connectors._CURRENT_CONNECTOR.set("scripts")
    cv_k = connectors._CURRENT_KIND.set("acts")
    try:
        # One source for the locked settings: the guard's. A second copy in the connector would drift away from it.
        orig_tz = scripts_guard._tablet_timezone
        scripts_guard._tablet_timezone = lambda: "Europe/Paris"
        try:
            r_tz = mod_scripts.script_add("Tracker", "Count the rows", "function rowsNow() { return 1; }")
        finally:
            scripts_guard._tablet_timezone = orig_tz
        ok(r_tz["ok"] is True, "the script settings come from the guard itself, so they always match: %s" % r_tz.get("msg"))

        # She wrote the code herself, so she has seen it: changing it right after adding needs no extra read ...
        sid_t = r_tz.get("script_id")
        r_own = mod_scripts.script_change("Tracker", "Count the rows twice", "function rowsNow() { return 2; }")
        ok(r_own["ok"] is True, "her own new script can be changed at once: %s" % r_own.get("code"))
        # ... but not over something he changed in the meantime.
        if len((FAKE.projects.get(sid_t) or {}).get("files") or []) == 2:
            FAKE.projects[sid_t]["files"][1]["source"] = "function rowsNow() { return 'his'; }"
        r_his = mod_scripts.script_change("Tracker", "Count them again", "function rowsNow() { return 3; }")
        ok(r_his["ok"] is False and r_his["code"] == "clash" and "'his'" in r_his["latest"]["code"], "his change right after hers is kept: %s" % r_his.get("code"))

        # Reading isn't changing: the time in the list stays that of the last change.
        def changed_at():
            return {x["file_id"]: x for x in mod_scripts.script_list()["scripts"]}[EMPTY_SHEET_ID]["updated_at"]
        t_before = changed_at()
        time.sleep(0.02)
        mod_scripts.script_read("Tracker")
        ok(changed_at() == t_before, "reading a script doesn't change its 'when'")

        # A project without code yet has no script to change.
        con_e = kit.open_db("scripts", "scripts.db")
        con_e.execute("update scripts set state = 'empty', seen_hash = '' where file_id = ?", (EMPTY_SHEET_ID,))
        con_e.close()
        n_b = len(FAKE.calls)
        r_e = mod_scripts.script_change("Tracker", "Change nothing", "function rowsNow() { return 4; }")
        ok(r_e["code"] == "no_script" and len(FAKE.calls) == n_b, "an empty project counts as no script yet: %s" % r_e["code"])
        con_e = kit.open_db("scripts", "scripts.db")
        con_e.execute("delete from scripts where file_id = ?", (EMPTY_SHEET_ID,))
        con_e.close()

        # The file itself is gone in his Drive: the answer is about the file, not about a script.
        FAKE.next_error = (404, {"error": {"code": 404, "message": "Requested entity was not found.", "status": "NOT_FOUND"}})
        r_nf = mod_scripts.script_add("Tracker", "Count the rows", "function rowsNow() { return 1; }")
        ok(r_nf["ok"] is False and r_nf["code"] == "file_gone" and "file" in r_nf["msg"].lower() and "script project" not in r_nf["msg"].lower(),
           "a file that's gone is called a file: %s" % r_nf["msg"])
    finally:
        connectors._CURRENT_KIND.reset(cv_k)
        connectors._CURRENT_CONNECTOR.reset(cv_s)

    # =========================================================================
    print("8. Before the card and at the tap")
    # =========================================================================
    def asked(tool, **args):
        taint.clear()
        return reg.call_tool_guarded(tool, args)

    def card_he_sees(rep):
        return next((p["summary"] for p in connectors.list_pending() if p["id"] == rep.get("confirm_id")), None)

    def tapped(rep):
        r = connectors.decide_pending(rep["confirm_id"], "confirm", door="app_button")[1]
        taint.clear()
        return r

    def code_in_google():
        return FAKE.projects[tr_id]["files"][1]["source"]

    # What can never work is said at once; he never gets a card for it.
    for label, rep, code in (
        ("a file she didn't make", asked("scripts_add", file=FOREIGN_FILE_ID, what="Add a formula", code="function f() {}"), "not_found"),
        ("code that reaches out", asked("scripts_add", file="Tracker", what="Send it away", code="function f() { MailApp.sendEmail('x'); }"), "bad_code"),
        ("a second script in one file", asked("scripts_add", file="Budget", what="Another script", code="function f() {}"), "has_script"),
        ("changing a script that isn't there", asked("scripts_change", file="Tracker", what="Change nothing", code="function f() {}"), "no_script"),
        ("a script nobody could start", asked("scripts_add", file="Tracker", what="Write the total", code="function addTotal() { SpreadsheetApp.getActiveSheet().getRange('A9').setValue('Total'); }"), "bad_code"),
    ):
        ok(rep.get("code") == code and not rep.get("confirm_id"), "no card for %s: %s" % (label, rep.get("msg") or rep))

    # With a menu Google asks him for permission the first time; without one it asks nothing (real files, Dec 24).
    MENU = "function onOpen() { SpreadsheetApp.getUi().createMenu('Mine').addItem('Total', 'addTotal').addToUi(); } function addTotal() { SpreadsheetApp.getActiveSheet().getRange('A9').setValue('Total'); }"
    ok("The first time you use its menu, Google asks for your permission." in mod_scripts.script_add_summary("Tracker", "Write the total", MENU)
       and "permission" not in mod_scripts.script_add_summary("Tracker", "Count the rows", "function rowsNow() { return 1; }"), "the card tells him beforehand: %s"
       % mod_scripts.script_add_summary("Tracker", "Write the total", MENU))
    ok(len(mod_scripts.script_add_summary("Tracker", "x" * 200, MENU.replace("addTotal", "addTotal" + "y" * 60))) <= 300, "a card stays short")
    # What he reads right after his tap, and she hears with his next message.
    use = mod_scripts._how_to_use
    ok(use(MENU, "sheet").startswith("Reload the file: its menu is there after about five seconds.") and "permission" in use(MENU, "sheet"), "a menu: %s" % use(MENU, "sheet"))
    ok(use("function onEdit(e) { e.range.setNote('x'); }", "sheet") == "Reload the file, then it works by itself.", "what runs by itself")
    ok(use("function " + "A" * 90 + "(x) { return x; }", "sheet").startswith("Ready for a cell"), "a function for a cell, even with a very long name")
    ok(all(len(use(c, k)) <= 160 for c, k in ((MENU, "sheet"), ("function onEdit(e) {}", "sheet"), ("function " + "A" * 90 + "(x) { return x; }", "sheet"))), "short enough to be shown")

    first = asked("scripts_add", file="Tracker", what="Count the rows", code="function rowsNow() { return 1; }\nfunction helper() { return 2; }")
    r_first = tapped(first)
    ok(r_first.get("state") == "confirmed" and r_first["result_summary"].endswith("Ready for a cell, like =rowsNow(...). Ask me to put it in, and I'll check what it shows."),
       "added after his tap, and he reads how to use it: %s" % r_first.get("result_summary"))
    tr_id = next(x["script_id"] for x in mod_scripts.script_list()["scripts"] if x["file_id"] == EMPTY_SHEET_ID)

    # The card for a change says what goes away.
    chg = asked("scripts_change", file="Tracker", what="Count twice", code="function rowsNow() { return 2; }\nfunction onOpen() {}")
    ok("Removes: helper." in (card_he_sees(chg) or "") and "Runs by itself when you open the file." in card_he_sees(chg),
       "his card names what is removed: %s" % card_he_sees(chg))
    ok(len(card_he_sees(chg)) <= 400 and "Removes" not in chg["summary"], "what comes from the file is only on his card, not in her answer: %s" % chg["summary"])

    # He edits the script between the card and his tap: his version stays, and he reads why in plain words.
    FAKE.projects[tr_id]["files"][1]["source"] = "function rowsNow() { return 'mine'; }"
    r_tap = tapped(chg)
    ok(r_tap.get("state") == "failed" and "'mine'" in code_in_google(), "his edit stays: %s" % r_tap)
    ok(r_tap.get("result_summary", "").startswith("Not changed: ") and "(" not in r_tap["result_summary"], "he reads a sentence, not a code: %s" % r_tap.get("result_summary"))

    # He edits before she asks: no card, she gets the script as it is now, and that is outside text.
    cl = asked("scripts_change", file="Tracker", what="Count again", code="function rowsNow() { return 3; }")
    ok(cl.get("code") == "clash" and not cl.get("confirm_id") and "'mine'" in cl["latest"]["code"] and taint.is_tainted(), "no card over his edit: %s" % cl.get("code"))

    # An old card never becomes right again by reading the file once more.
    old_card = asked("scripts_change", file="Tracker", what="Count again", code="function rowsNow() { return 4; }")
    FAKE.projects[tr_id]["files"][1]["source"] = "function rowsNow() { return 'mine again'; }"
    asked("scripts_read", file="Tracker")
    r_old = tapped(old_card)
    ok(r_old.get("state") == "failed" and "'mine again'" in code_in_google(), "an old card doesn't write over what she has read since: %s" % r_old)
    lie = asked("scripts_change", file="Tracker", what="Count again", code="function rowsNow() { return 5; }", seen="made-up")
    ok(lie.get("status") == "needs_confirm" and tapped(lie).get("state") == "confirmed", "a 'seen' she makes up herself counts for nothing")

    # He put something of his own beside her code: a change would delete it, because Google only takes a whole project (T262).
    FAKE.projects[tr_id]["files"].append({"name": "Page", "type": "HTML", "source": "<b>his</b>"})
    rd_own = asked("scripts_read", file="Tracker")
    ok(rd_own.get("his_own_files") == ["Page"], "reading names what he put there: %s" % rd_own.get("his_own_files"))
    own = asked("scripts_change", file="Tracker", what="Count again", code="function rowsNow() { return 7; }")
    ok(own.get("code") == "his_own_files" and "Page" in own["msg"] and not own.get("confirm_id"), "no card that would delete his file: %s" % own.get("msg"))
    FAKE.projects[tr_id]["files"].pop()
    late = asked("scripts_change", file="Tracker", what="Count again", code="function rowsNow() { return 7; }")
    FAKE.projects[tr_id]["files"].append({"name": "Extra", "type": "SERVER_JS", "source": "function his() {}"})
    r_late = tapped(late)
    ok(r_late.get("state") == "failed" and any(f["name"] == "Extra" for f in FAKE.projects[tr_id]["files"]), "nor at the tap: %s" % r_late.get("result_summary"))
    ok("something of yours beside my script" in r_late.get("result_summary", ""), "he reads why in a sentence")
    FAKE.projects[tr_id]["files"].pop()
    man = json.loads(FAKE.projects[tr_id]["files"][0]["source"])
    FAKE.projects[tr_id]["files"][0]["source"] = json.dumps({**man, "timeZone": "Europe/Paris"})
    ok(asked("scripts_change", file="Tracker", what="Count again", code="function rowsNow() { return 8; }").get("status") == "needs_confirm", "another time zone is no reason to stop")
    FAKE.projects[tr_id]["files"][0]["source"] = json.dumps({**man, "webapp": {"access": "ANYONE"}})
    ok(asked("scripts_change", file="Tracker", what="Count again", code="function rowsNow() { return 8; }").get("code") == "his_own_files", "settings he changed are")
    FAKE.projects[tr_id]["files"][0]["source"] = json.dumps(man)

    # A function of his own that nothing starts is his business: her change beside it isn't refused for it.
    LONELY = "function myTest() { SpreadsheetApp.getActiveSheet().getRange('A1').setValue('x'); }"
    ok(asked("scripts_change", file="Tracker", what="Count again", code="function rowsNow() { return 8; } " + LONELY).get("code") == "bad_code", "a new function that nothing starts: she hears it")
    keep = FAKE.projects[tr_id]["files"][1]["source"]
    FAKE.projects[tr_id]["files"][1]["source"] = "function rowsNow() { return 1; } " + LONELY
    asked("scripts_read", file="Tracker")
    his = asked("scripts_change", file="Tracker", what="Count again", code="function rowsNow() { return 8; } " + LONELY)
    ok(his.get("status") == "needs_confirm", "his own stays, and she may change hers: %s" % (his.get("msg") or his.get("status")))
    FAKE.projects[tr_id]["files"][1]["source"] = keep
    asked("scripts_read", file="Tracker")

    # What a script clears or deletes stands on the card.
    clr = asked("scripts_change", file="Tracker", what="Tidy up", code="function onOpen() { SpreadsheetApp.getUi().createMenu('Mine').addItem('Tidy', 'tidy').addToUi(); } function tidy() { SpreadsheetApp.getActiveSheet().getRange('A2:C9').clearContent(); }")
    ok("It clears or deletes things in the file." in (card_he_sees(clr) or ""), "the card says that it clears something: %s" % card_he_sees(clr))

    # A project that stayed empty, and he wrote something into it meanwhile.
    con_h = kit.open_db("scripts", "scripts.db")
    con_h.execute("update scripts set state = 'empty', seen_hash = '' where file_id = ?", (EMPTY_SHEET_ID,))
    con_h.close()
    r_fill = tapped(asked("scripts_add", file="Tracker", what="Count the rows", code="function rowsNow() { return 9; }"))
    ok(r_fill.get("state") == "failed" and "9" not in code_in_google(), "code he wrote into an empty project stays: %s" % r_fill.get("result_summary"))
    con_h = kit.open_db("scripts", "scripts.db")
    con_h.execute("update scripts set state = 'ready' where file_id = ?", (EMPTY_SHEET_ID,))
    con_h.close()
    asked("scripts_read", file="Tracker")

    # Google's own switch is off: she says so before a card for a change, he reads it after the tap for a new one.
    off = (403, {"error": {"code": 403, "message": "User has not enabled the Apps Script API. Enable it by visiting https://script.google.com/home/usersettings then retry.", "status": "PERMISSION_DENIED"}})
    FAKE.next_error = off
    ok(asked("scripts_change", file="Tracker", what="Count again", code="function rowsNow() { return 6; }").get("code") == "his_switch_off", "his switch is off: no card for a change")
    con_d = kit.open_db("scripts", "scripts.db")
    con_d.execute("delete from scripts where file_id = ?", (EMPTY_SHEET_ID,))
    con_d.close()
    add_off = asked("scripts_add", file="Tracker", what="Count the rows", code="function rowsNow() { return 1; }")
    FAKE.next_error = off
    r_off = tapped(add_off)
    ok("script.google.com/home/usersettings" in r_off.get("result_summary", ""), "he reads where the switch is: %s" % r_off.get("result_summary"))

    # =========================================================================
    print("9. No token or script code in any log (today.db, core.db)")
    # =========================================================================
    sensitive = [FAKE_ACCESS, FAKE_REFRESH, SECRET_CODE_1, SECRET_CODE_2, SECRET_CODE_3]
    for db_name in ("today.db", "core.db"):
        db_p = os.path.join(RIVIA_DIR, db_name)
        if not os.path.exists(db_p):
            continue
        con_l = sqlite3.connect(db_p)
        dump = "\n".join(con_l.iterdump())
        con_l.close()
        for secret in sensitive:
            ok(secret not in dump, "no secret or script code %r in %s" % (secret[:24], db_name))
finally:
    google.CONNECTOR_HTTP = ORIG_HTTP
    shutil.rmtree(TMP, ignore_errors=True)

print("\n%d checks, %d failed" % (CHECKS, len(FAILED)))
if FAILED:
    for f in FAILED:
        print("FAILED:", f)
    sys.exit(1)
print("scripts connector OK")
