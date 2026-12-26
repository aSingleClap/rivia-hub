"""Static checks for the Server Hub (public/index.html). No network, no tokens.

Skips cleanly when the hub page is not in this checkout (the tablet copy
of rivia.sh may live next to tablet/ only).
    python test_hub.py
"""
import os
import re
import sys
import tempfile

_TMP = tempfile.mkdtemp(prefix="rivia_hub_test_")
_DOT = os.path.join(_TMP, "dot-rivia")
os.makedirs(_DOT, mode=0o700, exist_ok=True)
os.environ.update(
    HOME=_TMP,
    RIVIA_DIR=os.path.join(_TMP, "rivia"),
    RIVIA_HOME=os.path.join(_TMP, "rivia"),
    RIVIA_DOTDIR=_DOT,
    RIVIA_DB=os.path.join(_TMP, "auth.db"),
    RIVIA_ADMIN_TOKEN_PATH=os.path.join(_DOT, "admin_token"),
    RIVIA_GOOGLE_TOKEN_PATH=os.path.join(_DOT, "google_token.json"),
)
for _k in ("RIVIA_CONNECTORS_DIR", "RIVIA_APPS_DIR"):
    os.environ.pop(_k, None)

import _paths  # tests/_paths.py: the one place tests learn where the code is
_paths.add_code_to_path()
PATH = os.path.join(_paths.REPO, "public", "index.html")

if not os.path.isfile(PATH):
    print("HUB SKIP · public/index.html is not present")
    sys.exit(0)

failed = 0


def ok(cond, label):
    global failed
    if cond:
        print("  ok ·", label)
    else:
        failed += 1
        print("FAIL ·", label)


src = open(PATH, encoding="utf-8").read()
ok(os.path.isfile(PATH) and len(src) > 1000, "public/index.html is present")

ok("sessionStorage.setItem(TOKEN_KEY, token)" in src
   or re.search(r"sessionStorage\.setItem\(\s*TOKEN_KEY", src),
   "the admin token can be stored in sessionStorage")
ok("tokenFromStores" in src and "sessionStorage.getItem(TOKEN_KEY)" in src,
   "the admin token is read from sessionStorage (and localStorage only if Remember is on)")
ok("function persistToken" in src and "if (remember) localStorage.setItem(TOKEN_KEY" in src,
   "Remember on this device writes the token to localStorage only when checked")
ok("rememberToken" in src and "Remember on this device" in src,
   "Connect has a Remember on this device checkbox")
ok("function forgetToken" in src and "clearStoredToken" in src
   and "localStorage.removeItem(TOKEN_KEY)" in src
   and "sessionStorage.removeItem(TOKEN_KEY)" in src,
   "Forget clears the token from sessionStorage and localStorage")
ok("if (typed) config.token = typed" in src,
   "Save does not wipe a stored token when the password field is empty after a refresh")
ok("localStorage.setItem('hub_token'" not in src,
   "the token is not written to localStorage except through persistToken / Remember")
ok(not re.search(r"eyJ[A-Za-z0-9_-]{8,}", src),
   "the page does not hardcode a token")
ok("https://mcp.rivia.observer" in src, "the default server URL is the tablet tunnel")
ok("https://hub.rivia.observer" in src,
   "errors mention the live hub origin for CORS")

ok("function restart()" in src and "mcpCall('restart'" in src,
   "Restart calls the hub restart tool")
ok("pollHealth" in src and "/health" in src and "HEALTH_WAIT_MS = 180000" in src,
   "Restart polls /health for up to 3 minutes after requesting the restart")
ok("back in " in src.lower() and "come back" in src.lower(),
   "Restart reports 'back in N s' or that she didn't come back")
ok("setTimeout(() => setStatus('running'), 500)" not in src,
   "the fake 500 ms restart animation is gone")
ok("onclick=\"setStatus('running')\"" not in src and "function setStatus(" not in src,
   "the fake Start and Stop buttons are gone")

for name in ("Status", "Doors", "Calls", "Restart"):
    ok(name in src, "the hub includes a %s card or control" % name)
ok("/hub/v1/mcp" in src and "adminMcpUrl" in src, "the hub talks to /hub/v1/mcp")
ok("Connect with an admin token" in src,
   "with no token the cards stay empty")
ok(".replace(/&/g, '&amp;')" in src and ".replace(/</g, '&lt;')" in src,
   "escapeHtml actually escapes markup")
ok("hasToken()" in src and "no_token" in src, "admin calls are skipped when no token is set")

ok("MCP_TIMEOUT_MS" in src and "AbortController" in src and "Timed out waiting for /hub/v1/mcp" in src,
   "admin MCP calls have a timeout and a clear error")
ok("parseMcpBody" in src and "text/event-stream" in src and "data:" in src,
   "the hub parses JSON and SSE MCP bodies")
ok("method: 'initialize'" in src and "notifications/initialized" in src,
   "the hub sends MCP initialize and notifications/initialized")
ok("Mcp-Session-Id" in src and "mcp-session-id" in src and "Mcp-Protocol-Version" in src,
   "the hub sends and stores Mcp-Session-Id and Mcp-Protocol-Version")
ok("Health is 200. Admin status loaded." in src
   and "Health is 200, but admin status failed" in src,
   "the health banner is updated after admin status succeeds or fails, not left on Loading")
ok("mcpCall('status'" in src and "mcpCall('doors'" in src
   and "mcpCall('calls'" in src and "mcpCall('restart'" in src,
   "Status, Doors, Calls and Restart call the four new hub tools")
ok(not any(t in src for t in ("hub_status", "list_tools", "list_calls", "restart_server",
                              "get_settings", "set_setting", "list_changes", "approve_change", "reject_change",
                              "undo_change", "list_actions", "view-settings", "view-pending")),
   "no old hub tool names or removed cards remain in public/index.html")

# Admin token expiry warning (< 2 days and expired)
ok("TOKEN_WARN_MS" in src and "admin_token_expires" in src
   and "less than 2 days" in src and "has expired" in src,
   "Status card warns when the admin token expires in less than 2 days or has expired")

# Calls filters: door, tool, failures_only
ok("callsDoor" in src and "callsTool" in src and "callsFailuresOnly" in src
   and "failures_only" in src,
   "Calls card has filters for door, tool and failures_only")

# Dec 7 (refactor 3e, D6): no selftest anywhere
ok("selftest" not in src.lower(), "no Selftest row, subtitle or selftest_ok check on the Status card")
ok("st.ok === false ? 'error' : 'ok'" in src, "the status light follows status's ok")

# Every element id used by getElementById in JS exists in the HTML
html_ids = set(re.findall(r'\bid="([^"]+)"', src))
js_ids = set(re.findall(r"getElementById\('([^']+)'\)", src))
missing_ids = sorted(js_ids - html_ids)
ok(not missing_ids, "every element id referenced by JS exists in the HTML (missing: %s)" % missing_ids)
ok("@media (max-width:" in src and "table-wrap" in src,
   "page includes responsive phone-width layout and horizontal scroll wrappers for tables")

# Phase 1d: Skills, Rules, Builder and Routines status sections (no new fetch calls)
fetch_calls = re.findall(r"\bfetch\s*\(", src)
ok(len(fetch_calls) == 3,
   "no new fetch calls added (still 3: /health test, /hub/v1/mcp, /health poll; got %d)" % len(fetch_calls))


def _js_function_body(source, fn_name):
    m = re.search(r"function\s+%s\s*\([^)]*\)\s*\{" % re.escape(fn_name), source)
    if not m:
        return ""
    depth = 1
    i = m.end()
    while i < len(source) and depth > 0:
        ch = source[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        i += 1
    return source[m.start():i] if depth == 0 else ""


for sec_id, empty_text, fn_name in (
    ("Skills", "No skills yet.", "renderStatusSkills"),
    ("Rules", "No rules yet.", "renderStatusRules"),
    ("Builder", "No requests yet.", "renderStatusBuilder"),
    ("Routines", "No routines yet.", "renderStatusRoutines"),
    ("Agents", "No agent data yet.", "renderStatusAgents"),
):
    ok(('id="status%sCard"' % sec_id) in src
       and ('id="status%sEmpty"' % sec_id) in src
       and ('id="status%sKv"' % sec_id) in src
       and empty_text in src,
       "Status view has %s card with empty state %r" % (sec_id, empty_text))
    sections_fn = _js_function_body(src, "renderStatusSections")
    ok(bool(sections_fn) and (fn_name + "(st)") in sections_fn,
       "%s is called from renderStatusSections (not just defined)" % fn_name)

ok("renderStatusSections(st)" in src and "renderStatusSections(null)" in src,
   "loadStatus and clearCardState update and clear all status sections together")

skills_fn = _js_function_body(src, "renderStatusSkills")
ok(bool(skills_fn)
   and "st.skills" in skills_fn
   and "!skills.length" in skills_fn
   and "empty.classList.remove('hidden')" in skills_fn
   and "s.name" in skills_fn
   and "s.on" in skills_fn
   and "s.valid" in skills_fn
   and "s.problems.length" in skills_fn
   and "fillKv(kv, rows)" in skills_fn
   and "s.problems.join" not in skills_fn
   and "s.problems[" not in skills_fn
   and "s.label" not in skills_fn,
   "renderStatusSkills handles empty and non-empty samples (name, on/off, valid, problems count only)")

rules_fn = _js_function_body(src, "renderStatusRules")
ok(bool(rules_fn)
   and "st.rules" in rules_fn
   and "total === 0" in rules_fn
   and "empty.classList.remove('hidden')" in rules_fn
   and "c.hard" in rules_fn
   and "c.soft" in rules_fn
   and "c.pending" in rules_fn
   and "fillKv(kv, rows)" in rules_fn,
   "renderStatusRules handles empty/zero and non-empty samples (per-connector hard/soft/pending counts)")

import rivia_builder as _builder  # noqa: E402
builder_fn = _js_function_body(src, "renderStatusBuilder")
ok(bool(builder_fn)
   and "st.builder" in builder_fn
   and "total === 0" in builder_fn
   and "empty.classList.remove('hidden')" in builder_fn
   and all(("'" + s + "'") in builder_fn for s in _builder.STATUSES)
   and "fillKv(kv, rows)" in builder_fn,
   "renderStatusBuilder handles empty/zero and non-empty samples (counts by status)")

routines_fn = _js_function_body(src, "renderStatusRoutines")
ok(bool(routines_fn)
   and "st.routines" in routines_fn
   and "!routines.length" in routines_fn
   and "empty.classList.remove('hidden')" in routines_fn
   and "r.name" in routines_fn
   and "r.on" in routines_fn
   and "r.valid" in routines_fn
   and "r.next_due" in routines_fn
   and "r.last_run_status" in routines_fn
   and "fillKv(kv, rows)" in routines_fn,
   "renderStatusRoutines handles empty and non-empty samples (name, on/off, valid, next_due, last_run_status)")

import rivia_agent_jobs as _agent_jobs  # noqa: E402
agents_fn = _js_function_body(src, "renderStatusAgents")
ok(bool(agents_fn)
   and "st.agents.scores" in agents_fn
   and all(("'" + a + "'") in agents_fn for a in _agent_jobs.AGENTS)
   and "'Claude Code'" in agents_fn
   and "'Codex'" in agents_fn
   and "'Antigravity'" in agents_fn
   and "' approved, '" in agents_fn
   and "' rejected'" in agents_fn
   and "fillKv(kv, rows)" in agents_fn
   and ".goal" not in agents_fn
   and ".answer" not in agents_fn
   and ".pr_url" not in agents_fn,
   "renderStatusAgents shows one score row per agent (approved/rejected counts only, no job text)")

# Phase 1c: Privacy page matches every Google OAuth scope the non-test code can request
PRIVACY = os.path.join(_paths.REPO, "public", "privacy.html")
if os.path.isfile(PRIVACY):
    import json
    import rivia_google as _google

    priv = open(PRIVACY, encoding="utf-8").read()
    SCOPE_PREFIX = "https://www.googleapis.com/auth/"
    SCOPE_RE = re.compile(r"https://www\.googleapis\.com/auth/([A-Za-z0-9._-]+)")

    def _short_scope(s):
        return s[len(SCOPE_PREFIX):] if s.startswith(SCOPE_PREFIX) else s

    required_full = set(_google.REQUIRED_SCOPES)
    manifest_full = set()
    connectors_dir = _paths.CODE / "connectors"
    if connectors_dir.is_dir():
        for entry in sorted(os.listdir(connectors_dir)):
            mpath = connectors_dir / entry / "manifest.json"
            if not mpath.is_file():
                continue
            mdata = json.loads(mpath.read_text(encoding="utf-8"))
            for s in mdata.get("google_scopes") or ():
                if isinstance(s, str) and s.strip():
                    manifest_full.add(s.strip())
            for t in mdata.get("tools") or ():
                if isinstance(t, dict):
                    for s in t.get("needs_scopes") or ():
                        if isinstance(s, str) and s.strip():
                            manifest_full.add(s.strip())

    scanned_full = set()
    for root, dirs, files in os.walk(_paths.CODE):
        dirs[:] = [d for d in dirs if d not in ("tests", "__pycache__")]
        for fn in files:
            if not fn.endswith((".py", ".json", ".sh")):
                continue
            fpath = os.path.join(root, fn)
            txt = open(fpath, encoding="utf-8", errors="replace").read()
            for m in SCOPE_RE.finditer(txt):
                scanned_full.add(SCOPE_PREFIX + m.group(1))

    # OIDC_SCOPES (sign-in identity only, returned by Google) and LEGACY_PHONE_SCOPES
    # (legacy Android APK allowlist in unexpected_scopes; never requested by hub code).
    allowed_identity_full = frozenset({
        SCOPE_PREFIX + "userinfo.email",
        SCOPE_PREFIX + "userinfo.profile",
    })
    allowed_legacy_full = frozenset({
        SCOPE_PREFIX + "calendar.app.created",
    })
    oidc_full = {s for s in _google.OIDC_SCOPES if s.startswith(SCOPE_PREFIX)}
    legacy_full = set(_google.LEGACY_PHONE_SCOPES)
    ok(oidc_full <= allowed_identity_full,
       "rivia_google.OIDC_SCOPES contains only sign-in identity scopes (%s)" % sorted(oidc_full))
    ok(legacy_full <= allowed_legacy_full,
       "rivia_google.LEGACY_PHONE_SCOPES contains only the known legacy APK scope (%s)" % sorted(legacy_full))
    ok(not ((required_full | manifest_full) & (allowed_identity_full | allowed_legacy_full)),
       "neither OIDC identity scopes nor legacy APK scopes are requested by core or app manifests")

    code_scopes = {
        _short_scope(s)
        for s in (required_full | manifest_full | (scanned_full - oidc_full - legacy_full))
    }
    page_scopes = {s.strip() for s in re.findall(r"<code>([^<]+)</code>", priv)}
    ok(bool(code_scopes) and page_scopes == code_scopes,
       "privacy page scopes match every Google OAuth scope the code can request (page=%s code=%s)"
       % (sorted(page_scopes), sorted(code_scopes)))

    priv_low = priv.lower()
    ok("locked" in priv_low and "deleting an event always needs your tap to confirm" in priv_low
       and "unless you choose to let rivia do it on her own" in priv_low,
       "privacy page says Calendar changes stay locked, deletes always need a tap, and adds/changes may not once Jordan allows")
    ok("gmail.readonly" in priv and "gmail.modify" in priv and "only when you switch mail sorting on" in priv_low
       and "takes it out of the inbox" in priv_low and "never sends or deletes email" in priv_low,
       "privacy page says what the second Gmail permission is for, that it is only asked for with mail sorting, and never sends or deletes")
    ok("drive.file" in priv and "only the files it created itself" in priv_low,
       "privacy page says drive.file covers only the files Rivia created")
    ok("gemini" in priv_low,
       "privacy page mentions Gemini")
    ok("overnight" in priv_low, "privacy page says Gemini also reviews the day's notes overnight")

print("\nHUB PASS" if failed == 0 else "\nHUB FAIL (%d)" % failed)
sys.exit(1 if failed else 0)
