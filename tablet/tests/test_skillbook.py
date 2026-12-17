"""Builder K1 (skill track): skillbook format, plain-code checker, per-skill switch OFF by default,
Hub status skills section, and Rivia's read-only my_skills / read_skill tools.

Uses fixture skills in a throwaway temp folder (never writes in tablet/skills or ~/rivia).
    python test_skillbook.py
"""
import asyncio
import json
import os
import secrets
import shutil
import socket
import sys
import tempfile
import threading
import time

import _paths  # tests/_paths.py: the one place tests learn where the code is
_paths.add_code_to_path()

TMP = tempfile.mkdtemp()
DOT = os.path.join(TMP, "dot")
os.makedirs(DOT, mode=0o700)
RIVIA_DIR = os.path.join(TMP, "rivia")
os.makedirs(os.path.join(RIVIA_DIR, "logs"), exist_ok=True)
os.makedirs(os.path.join(RIVIA_DIR, "state"), exist_ok=True)
SKILLS_DIR = os.path.join(TMP, "skills")
os.makedirs(SKILLS_DIR, exist_ok=True)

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
    RIVIA_SKILLS_DIR=SKILLS_DIR,
)

import uvicorn  # noqa: E402
from fastmcp import Client  # noqa: E402

import rivia_admin as admin  # noqa: E402
import rivia_connectors as connectors  # noqa: E402
import rivia_auth as ra  # noqa: E402
import rivia_registry as reg  # noqa: E402
import rivia_server as rs  # noqa: E402
import rivia_skillbook as sb  # noqa: E402
import rivia_skills as trust_skills  # noqa: E402
import rivia_taint as taint  # noqa: E402
import rivia_toggles as toggles  # noqa: E402

FAILED = 0
CHECKS = 0


def ok(cond, label):
    global FAILED, CHECKS
    CHECKS += 1
    if cond:
        print("  ok ·", label)
    else:
        print("FAIL ·", label)
        FAILED += 1


def make_skill(root, folder_name, meta=None, md=None, *, raw_json=None):
    folder = os.path.join(root, folder_name)
    os.makedirs(folder, exist_ok=True)
    if raw_json is not None:
        with open(os.path.join(folder, "skill.json"), "w", encoding="utf-8") as fh:
            fh.write(raw_json)
    elif meta is not None:
        with open(os.path.join(folder, "skill.json"), "w", encoding="utf-8") as fh:
            json.dump(meta, fh, indent=2)
    if md is not None:
        with open(os.path.join(folder, "skill.md"), "w", encoding="utf-8") as fh:
            fh.write(md)
    return folder


def valid_meta(name="morning_brief", **overrides):
    data = {
        "name": name,
        "label": "Morning Brief",
        "summary": "Helps summarize the start of Jordan's day using read-only checks.",
        "version": "1.0.0",
        "connector": None,
        "uses_tools": ["check_myself", "calendar_list_events"],
        "author": "claude-code",
    }
    data.update(overrides)
    return data


VALID_MD = (
    "# Morning Brief\n\n"
    "1. Best way to start is to check the important emails.\n"
    "2. From the calendar, list the main blocks without guessing.\n"
    "3. Keep task-based reminders brief and wait for Jordan to confirm changes.\n"
)

# =============================================================================
print("1. Real tablet/skills/ ships with README.md and NO skill folders")
# =============================================================================
real_skills_dir = os.path.join(str(_paths.CODE), "skills")
ok(os.path.isdir(real_skills_dir), "tablet/skills/ directory exists")
ok(os.path.isfile(os.path.join(real_skills_dir, "README.md")), "tablet/skills/README.md exists")
real_skill_subdirs = [
    e for e in os.listdir(real_skills_dir)
    if not e.startswith(".") and e != "__pycache__" and os.path.isdir(os.path.join(real_skills_dir, e))
]
ok(real_skill_subdirs == [], "tablet/skills/ ships with NO real skill folders: %s" % real_skill_subdirs)

# =============================================================================
print("2. Checker: a good skill passes (standalone and connector-backed, off-switch connector tool accepted)")
# =============================================================================
CHECK_TMP = os.path.join(TMP, "check_cases")
os.makedirs(CHECK_TMP, exist_ok=True)

good_dir = make_skill(CHECK_TMP, "morning_brief", valid_meta("morning_brief"), VALID_MD)
ok(sb.check_skill(good_dir) == [], "good standalone skill passes (including off-switch connector tool): %s" % sb.check_skill(good_dir))

good_conn_dir = make_skill(
    CHECK_TMP,
    "cal_helper",
    valid_meta("cal_helper", label="Calendar Helper", connector="calendar", uses_tools=["calendar_list_events"]),
    "Check today's events with calendar_list_events and keep the summary short.\n",
)
ok(sb.check_skill(good_conn_dir) == [], "good connector-backed skill passes: %s" % sb.check_skill(good_conn_dir))

# =============================================================================
print("3. Checker: one test per rule (and never echoes a matched secret)")
# =============================================================================
# 3.1 fenced code
p = sb.check_skill(make_skill(CHECK_TMP, "bad_fence", valid_meta("bad_fence"), "Do this:\n```\nhello\n```\n"))
ok(bool(p) and any("fenced" in s.lower() for s in p), "fenced code rejected: %s" % p)

# 3.2 import line (and other code prefixes + <script)
p = sb.check_skill(make_skill(CHECK_TMP, "bad_import", valid_meta("bad_import"), "Steps:\nimport os\n"))
ok(bool(p) and any("line 2" in s.lower() for s in p), "import line rejected with line number: %s" % p)

for idx, code_line in enumerate(("from sys import path", "def run():", "class Foo:", "curl example", "$ ls", "sudo reboot", "rm -rf /", "<script>alert(1)</script>")):
    cname = "bad_code_%d" % idx
    pc = sb.check_skill(make_skill(CHECK_TMP, cname, valid_meta(cname), "Note:\n%s\n" % code_line))
    ok(bool(pc), "code/script line %r rejected: %s" % (code_line, pc))

# 3.3 URL
p = sb.check_skill(make_skill(CHECK_TMP, "bad_url", valid_meta("bad_url"), "See https://example.org/docs for info.\n"))
ok(bool(p) and any("link" in s.lower() for s in p), "URL rejected: %s" % p)

# 3.4 word.tld
p = sb.check_skill(make_skill(CHECK_TMP, "bad_domain", valid_meta("bad_domain"), "Visit example.com for details.\n"))
ok(bool(p) and any("link" in s.lower() for s in p), "word.tld domain rejected: %s" % p)

# 3.5 email
p = sb.check_skill(make_skill(CHECK_TMP, "bad_email", valid_meta("bad_email"), "Reach jordan.doe@example.org anytime.\n"))
ok(bool(p) and any("email" in s.lower() for s in p) and "jordan.doe@example.org" not in " ".join(p),
   "email rejected without echoing address: %s" % p)

# 3.6 phone number (7+ digits once spaces/dashes/dots/brackets removed)
p = sb.check_skill(make_skill(CHECK_TMP, "bad_phone", valid_meta("bad_phone"), "Call (555) 123-4567 after lunch.\n"))
ok(bool(p) and any("phone" in s.lower() for s in p) and "4567" not in " ".join(p),
   "phone number rejected without echoing number: %s" % p)

p_ph7 = sb.check_skill(make_skill(CHECK_TMP, "bad_phone_short", valid_meta("bad_phone_short"), "Dial 555.1234.\n"))
ok(bool(p_ph7) and any("phone" in s.lower() for s in p_ph7), "7-digit phone with dot rejected: %s" % p_ph7)

# 3.7 street address
p = sb.check_skill(make_skill(CHECK_TMP, "bad_street", valid_meta("bad_street"), "Drive to 123 North Main Ave tomorrow.\n"))
ok(bool(p) and any("street" in s.lower() for s in p) and "Main" not in " ".join(p),
   "street address rejected without echoing address: %s" % p)

# 3.8 key-like strings (and check problem text NEVER contains the secret)
fake_keys = [
    "AIzaSyFakeKeyValue999999",
    "sk-FakeOpenAiSecretToken12345",
    "ghp_FakeGithubToken987654",
    "xoxb-FakeSlackToken1234",
    "-----BEGIN PRIVATE KEY-----",
    "Bearer SuperSecretHeaderVal",
    "AbCdEfGhIjKlMnOpQrSt1234",  # 24 chars, letters + digits
]
for idx, secret_val in enumerate(fake_keys):
    kname = "bad_key_%d" % idx
    pk = sb.check_skill(make_skill(CHECK_TMP, kname, valid_meta(kname), "Line one.\nLine two.\nLine three.\nUse %s here.\n" % secret_val))
    joined = " ".join(pk)
    ok(bool(pk) and any("key-like" in s.lower() and "line 4" in s.lower() for s in pk) and secret_val not in joined,
       "key-like string #%d rejected on line 4 without echoing secret: %s" % (idx, pk))

# 3.9 6-digit run
p = sb.check_skill(make_skill(CHECK_TMP, "bad_digits", valid_meta("bad_digits"), "Code is 654321 for pickup.\n"))
ok(bool(p) and any("6" in s and "digit" in s.lower() for s in p) and "654321" not in " ".join(p),
   "6-digit run rejected without echoing digits: %s" % p)

# 3.10 too long (> 6,000 chars)
p = sb.check_skill(make_skill(CHECK_TMP, "bad_long", valid_meta("bad_long"), ("a " * 3001)))
ok(bool(p) and any("6000" in s or "6,000" in s for s in p), "over 6,000 chars rejected: %s" % p)

# 3.11 empty
p = sb.check_skill(make_skill(CHECK_TMP, "bad_empty", valid_meta("bad_empty"), "   \n\t\n"))
ok(bool(p) and any("empty" in s.lower() for s in p), "empty skill.md rejected: %s" % p)

# 3.12 unknown key
p = sb.check_skill(make_skill(CHECK_TMP, "bad_extra", valid_meta("bad_extra", sneak=True), VALID_MD))
ok(bool(p) and any("unknown key" in s.lower() for s in p), "unknown key in skill.json rejected: %s" % p)

# 3.13 name mismatch
p = sb.check_skill(make_skill(CHECK_TMP, "folder_a", valid_meta("folder_b"), VALID_MD))
ok(bool(p) and any("folder" in s.lower() for s in p), "name/folder mismatch rejected: %s" % p)

# 3.14 unknown connector
p = sb.check_skill(make_skill(CHECK_TMP, "bad_connector", valid_meta("bad_connector", connector="nonexistent_conn"), VALID_MD))
ok(bool(p) and any("connector" in s.lower() for s in p), "unknown connector rejected: %s" % p)

# 3.15 unknown uses_tools name
p = sb.check_skill(make_skill(CHECK_TMP, "bad_tool", valid_meta("bad_tool", uses_tools=["totally_fake_tool"]), VALID_MD))
ok(bool(p) and any("uses_tools" in s.lower() or "tool" in s.lower() for s in p), "unknown uses_tools rejected: %s" % p)

# Extra schema & banned-content-in-label/summary checks
p_lbl = sb.check_skill(make_skill(CHECK_TMP, "bad_label_len", valid_meta("bad_label_len", label="L" * 41), VALID_MD))
ok(bool(p_lbl) and any("label" in s.lower() for s in p_lbl), "label > 40 chars rejected: %s" % p_lbl)

p_sum = sb.check_skill(make_skill(CHECK_TMP, "bad_sum_len", valid_meta("bad_sum_len", summary="S" * 161), VALID_MD))
ok(bool(p_sum) and any("summary" in s.lower() for s in p_sum), "summary > 160 chars rejected: %s" % p_sum)

p_sum_key = sb.check_skill(make_skill(CHECK_TMP, "bad_sum_key", valid_meta("bad_sum_key", summary="Uses ghp_SecretToken999"), VALID_MD))
ok(bool(p_sum_key) and any("summary" in s.lower() for s in p_sum_key) and "ghp_SecretToken999" not in " ".join(p_sum_key),
   "key-like string in summary rejected without echoing secret: %s" % p_sum_key)

p_lbl_url = sb.check_skill(make_skill(CHECK_TMP, "bad_lbl_url", valid_meta("bad_lbl_url", label="See example.com"), VALID_MD))
ok(bool(p_lbl_url) and any("label" in s.lower() for s in p_lbl_url), "banned link in label rejected: %s" % p_lbl_url)

p_auth = sb.check_skill(make_skill(CHECK_TMP, "bad_author", valid_meta("bad_author", author="rivia"), VALID_MD))
ok(bool(p_auth) and any("author" in s.lower() for s in p_auth), "non-builder author ('rivia') rejected: %s" % p_auth)

# =============================================================================
print("4. Loader, server start with broken skill.json, Hub status, switches, visibility & MCP tools")
# =============================================================================
# Populate temp SKILLS_DIR with:
#   - standalone_skill (valid, connector=null)
#   - mail_skill (valid, connector="gmail")
#   - broken_json (invalid broken JSON)
#   - banned_skill (invalid: contains key-like string)
make_skill(
    SKILLS_DIR,
    "standalone_skill",
    valid_meta("standalone_skill", label="Standalone Guide", summary="General checklist for morning check-ins.", connector=None, uses_tools=["check_myself"]),
    "Step one: call check_myself and summarize clearly.\n",
)
make_skill(
    SKILLS_DIR,
    "mail_skill",
    valid_meta("mail_skill", label="Inbox Guide", summary="How to look over important emails.", connector="gmail", uses_tools=["gmail_check_important"]),
    "Call gmail_check_important for recent mail and highlight items that need attention.\n",
)
make_skill(SKILLS_DIR, "broken_json", raw_json='{"name": "broken_json", bad json', md="Hello.\n")
make_skill(
    SKILLS_DIR,
    "banned_skill",
    valid_meta("banned_skill", label="Banned Secret"),
    "Never put AIzaSyTopSecret999999 in a skill.\n",
)

# Start real HTTP server (build_doors -> connectors.load_all -> skillbook.load_skills)
with socket.socket() as s:
    s.bind(("127.0.0.1", 0))
    PORT = s.getsockname()[1]

server = uvicorn.Server(uvicorn.Config(rs.public_app(), host="127.0.0.1", port=PORT, log_level="warning"))
threading.Thread(target=server.run, daemon=True).start()
for _ in range(200):
    if server.started:
        break
    time.sleep(0.05)
ok(server.started, "server started cleanly despite broken skill.json and invalid skill")

BASE = "http://127.0.0.1:%d" % PORT
APP_TOK = ra.mint_door_token("app", 1)["token"]
ADMIN_TOK = ra.mint_door_token("admin", 1)["token"]

# Switches registered OFF by default for valid skills only; none for invalid skills
ok("skill.standalone_skill" in toggles.BY_ID and toggles.DEFAULTS["skill.standalone_skill"] is False
   and toggles.BY_ID["skill.standalone_skill"]["layer"] == 10
   and not toggles.runs("skill.standalone_skill"),
   "valid skill switch skill.standalone_skill registered at layer 10, OFF by default")
ok("skill.mail_skill" in toggles.BY_ID and not toggles.runs("skill.mail_skill"),
   "valid connector skill switch skill.mail_skill registered OFF by default")
ok("skill.broken_json" not in toggles.BY_ID and "skill.banned_skill" not in toggles.BY_ID,
   "invalid skills do NOT register switches")

# Non-app_button door cannot flip a skill switch
refused = False
try:
    toggles.set_switch("skill.standalone_skill", True, door="app")
except toggles.ToggleError as e:
    refused = e.code == "not_allowed"
ok(refused and not toggles.runs("skill.standalone_skill"), "only door app_button can change a skill switch")


async def run_mcp_checks():
    RIVIA_URL = BASE + "/rivia/v1/mcp"
    HUB_URL = BASE + "/hub/v1/mcp"

    # Check tool listing and descriptions
    async with Client(RIVIA_URL, auth=APP_TOK) as c:
        tool_objs = {t.name: t for t in await c.list_tools()}
        ok({"check_myself", "my_tools", "my_recent_tool_use", "my_skills", "read_skill"} <= set(tool_objs),
           "Rivia's door lists my_skills and read_skill alongside existing built-ins: %s" % sorted(tool_objs))
        for tname in ("my_skills", "read_skill"):
            desc = (tool_objs[tname].description or "").lower()
            ok("read-only" in desc and "hard rules" in desc and "locks" in desc,
               "%s description states read-only and never overrides hard rules or tool locks" % tname)

        # While all switches are OFF: my_skills is empty, read_skill gives identical not_available for off and missing
        taint.clear()
        ms_off = await c.call_tool("my_skills", {}, raise_on_error=False)
        rs_off = (await c.call_tool("read_skill", {"name": "standalone_skill"}, raise_on_error=False)).structured_content or {}
        rs_miss = (await c.call_tool("read_skill", {"name": "no_such_skill"}, raise_on_error=False)).structured_content or {}
        rs_bad = (await c.call_tool("read_skill", {"name": "banned_skill"}, raise_on_error=False)).structured_content or {}

        ok(ms_off.data == [], "my_skills is [] while all skill switches are off: %r" % (ms_off.data,))
        expected_na = {"ok": False, "code": "not_available", "say": "That skill isn't switched on."}
        ok(rs_off == expected_na and rs_miss == expected_na and rs_bad == expected_na,
           "read_skill gives identical not_available for off, missing, and invalid skills: %s / %s" % (rs_off, rs_miss))
        ok(not taint.is_tainted(), "calling my_skills and read_skill (off) does not start taint")

        # Turn skill.standalone_skill ON: listed in my_skills, readable via read_skill, still no taint
        toggles.set_switch("skill.standalone_skill", True, door="app_button", note="turn on standalone")
        ms_on = await c.call_tool("my_skills", {}, raise_on_error=False)
        rs_on = (await c.call_tool("read_skill", {"name": "standalone_skill"}, raise_on_error=False)).structured_content or {}
        ok(ms_on.data == [{
            "name": "standalone_skill",
            "label": "Standalone Guide",
            "summary": "General checklist for morning check-ins.",
            "connector": None,
        }], "after switching standalone_skill on, my_skills lists it: %r" % (ms_on.data,))
        ok(rs_on == {
            "ok": True,
            "name": "standalone_skill",
            "label": "Standalone Guide",
            "text": "Step one: call check_myself and summarize clearly.\n",
            "uses_tools": ["check_myself"],
        }, "read_skill returns full text and uses_tools for visible skill: %r" % (rs_on,))
        ok(not taint.is_tainted(), "reading a skill via my_skills/read_skill does NOT start the 10-minute taint")

        # Connector-backed skill: skill.mail_skill ON while connector.gmail OFF -> STILL hidden!
        toggles.set_switch("skill.mail_skill", True, door="app_button", note="turn on mail skill while connector off")
        ok(not toggles.runs("connector.gmail"), "connector.gmail is OFF")
        ms_conn_off = await c.call_tool("my_skills", {}, raise_on_error=False)
        rs_conn_off = (await c.call_tool("read_skill", {"name": "mail_skill"}, raise_on_error=False)).structured_content or {}
        ok([s["name"] for s in ms_conn_off.data] == ["standalone_skill"],
           "with connector.gmail OFF, mail_skill stays hidden even though skill.mail_skill is ON")
        ok(rs_conn_off == expected_na,
           "read_skill returns same not_available when connector switch is off: %r" % (rs_conn_off,))

        # Turn connector.gmail ON -> both skills visible, sorted by name (mail_skill before standalone_skill)
        toggles.set_switch("connector.gmail", True, door="app_button", note="turn on gmail connector")
        ms_both = await c.call_tool("my_skills", {}, raise_on_error=False)
        rs_mail = (await c.call_tool("read_skill", {"name": "mail_skill"}, raise_on_error=False)).structured_content or {}
        ok([s["name"] for s in ms_both.data] == ["mail_skill", "standalone_skill"],
           "turning connector.gmail ON exposes mail_skill, sorted by name: %r" % (ms_both.data,))
        ok(rs_mail.get("ok") is True and rs_mail.get("name") == "mail_skill"
           and rs_mail.get("uses_tools") == ["gmail_check_important"]
           and "gmail_check_important" in rs_mail.get("text", ""),
           "read_skill returns mail_skill text once both skill and connector switches are ON")
        ok(not taint.is_tainted(), "reading connector-backed skill still does NOT start taint")

    # Hub status reports skills section (valid, on/off, problems, no echoed secrets)
    async with Client(HUB_URL, auth=ADMIN_TOK) as hc:
        hub_st = (await hc.call_tool("status", {}, raise_on_error=False)).structured_content or {}
    ok(hub_st.get("ok") is True and isinstance(hub_st.get("skills"), list),
       "Hub status includes top-level 'skills' list")
    by_skill = {s["name"]: s for s in hub_st["skills"]}
    ok(set(by_skill) == {"standalone_skill", "mail_skill", "broken_json", "banned_skill"},
       "Hub status skills section lists all discovered skills (valid and invalid): %s" % sorted(by_skill))
    ok(by_skill["standalone_skill"]["valid"] is True and by_skill["standalone_skill"]["on"] is True
       and by_skill["standalone_skill"]["problems"] == [],
       "Hub status reports standalone_skill valid=True, on=True, problems=[]")
    ok(by_skill["mail_skill"]["valid"] is True and by_skill["mail_skill"]["on"] is True
       and by_skill["mail_skill"]["connector"] == "gmail",
       "Hub status reports mail_skill valid=True, on=True, connector='gmail'")
    ok(by_skill["broken_json"]["valid"] is False and by_skill["broken_json"]["on"] is False
       and bool(by_skill["broken_json"]["problems"]),
       "Hub status reports broken_json valid=False, on=False with problems: %s" % by_skill["broken_json"])
    ok(by_skill["banned_skill"]["valid"] is False and by_skill["banned_skill"]["on"] is False
       and bool(by_skill["banned_skill"]["problems"])
       and "AIzaSyTopSecret999999" not in json.dumps(by_skill["banned_skill"]),
       "Hub status reports banned_skill invalid without echoing secret: %s" % by_skill["banned_skill"])


asyncio.run(run_mcp_checks())
server.should_exit = True

# =============================================================================
print("5. Reload removes switch for deleted skill folder; connectors.load_all reloads skillbook")
# =============================================================================
shutil.rmtree(os.path.join(SKILLS_DIR, "standalone_skill"))
connectors.load_all()
ok("skill.standalone_skill" not in toggles.BY_ID and "skill.standalone_skill" not in toggles.SWITCHES,
   "removing a skill folder and reloading removes its switch")
ok("skill.mail_skill" in toggles.BY_ID and toggles.runs("skill.mail_skill"),
   "remaining skill switch stays registered with its saved state")
ok([s["name"] for s in reg.my_skills()] == ["mail_skill"],
   "my_skills reflects removed skill immediately after connectors.load_all() reload")

# =============================================================================
print("6. Trust skill tree (mind/rivia_skills.py) is untouched")
# =============================================================================
ok(hasattr(trust_skills, "MODES") and hasattr(trust_skills, "CORE") and hasattr(trust_skills, "tool_names"),
   "mind/rivia_skills.py trust skill tree intact")
ok("my_skills" in trust_skills.tool_names() and "read_skill" in trust_skills.tool_names(),
   "rivia_skills.tool_names() sees the two new registry built-ins")

# Cleanup temp toggles/skills
os.environ.pop("RIVIA_SKILLS_DIR", None)
sb.load_skills()

print("\n%d checks, %d failed" % (CHECKS, FAILED))
sys.exit(1 if FAILED else 0)
