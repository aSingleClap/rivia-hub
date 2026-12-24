#!/usr/bin/env python3
"""Unit tests for the iron-1 repairs (T247):
1. hand_off / suggest_goal / check_my_plan step schema, args_json, connector prefix stripping, reason-only refusal
2. meta-tool descriptions (never call before doing what he asked for)
3. self_facts_tools_clause() switched-off features notice
4. said_himself() across two chats within 5 minutes
5. rivia_notebooks.tool_add_note() taint rule (his own words within 5 min)
6. files_connector._edit_doc append newline + create_pending duplicate card guard
7. calendar_reminder_add no-time reminder defaults to end of quiet hours
"""
import asyncio
import json
import os
import sys
import tempfile
import time
from unittest.mock import patch

TMP = tempfile.mkdtemp(prefix="rivia_iron_repairs_")
os.environ["RIVIA_DIR"] = TMP
os.environ["RIVIA_HOME"] = TMP

TABLET = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, TABLET)
import rivia_paths; rivia_paths.add()
sys.path.insert(0, os.path.join(TABLET, "connectors/files"))

import rivia_taint as taint
import rivia_action_gate as gate
import rivia_registry as registry
import rivia_jobs as jobs
import rivia_handoff as handoff
import rivia_notebooks as nb
import rivia_connectors as connectors
import files_connector as fc

passed = 0
failed = 0

def ok(cond, msg):
    global passed, failed
    if cond:
        passed += 1
        print(f"  ok . {msg}")
    else:
        failed += 1
        print(f"  FAIL . {msg}")

# 1. Typed schema on hand_off, suggest_goal, check_my_plan + args_json + prefix strip + reason-only refusal
from mcp.server.mcpserver import MCPServer as FastMCP
mcp = FastMCP("test-schema")
mcp.tool()(registry.hand_off)
mcp.tool()(registry.suggest_goal)
mcp.tool()(registry.check_my_plan)
tools_map = {t.name: t.input_schema for t in asyncio.run(mcp.list_tools())}
ho_schema = json.dumps(tools_map["hand_off"])
ok("args_json" in ho_schema and '"tool"' in ho_schema and '"reason"' in ho_schema and '"skill"' in ho_schema,
   "FastMCP hand_off schema exposes step fields (tool, args_json, reason, skill)")
sg_schema = json.dumps(tools_map["suggest_goal"])
ok("args_json" in sg_schema and '"tool"' in sg_schema, "FastMCP suggest_goal schema exposes step fields")
cp_schema = json.dumps(tools_map["check_my_plan"])
ok("args_json" in cp_schema and '"tool"' in cp_schema, "FastMCP check_my_plan schema exposes step fields")

steps_norm = jobs._steps([{"tool": "calendar.my_tools", "args_json": '{"x": 1}'}])
ok(steps_norm == [{"tool": "my_tools", "args": {"x": 1}}], f"jobs._steps accepts args_json and strips prefix: {steps_norm}")

try:
    handoff._clean_jobs([{"name": "empty", "steps": [{"reason": "just think"}]}])
    ok(False, "handoff._clean_jobs should reject reason-only job")
except ValueError as exc:
    ok("reading tool step" in str(exc).lower(), f"handoff._clean_jobs rejects reason-only job: {exc}")

# 2. Meta-tool descriptions warn against calling before acting
for name in ("my_tools", "my_recent_tool_use", "my_skills", "check_my_plan", "search_rules"):
    entry = registry.entry_by_name(name)
    desc = (entry.description or "").lower()
    ok("never before doing what he asked for" in desc and "already checks every rule" in desc,
       f"meta-tool {name} warns not to call before acting")

# 3. self_facts_tools_clause() lists switched-off features
clause = registry.self_facts_tools_clause()
ok("Switched off right now:" in clause and "deep research" in clause and "instead of pretending" in clause,
   "self_facts_tools_clause names switched-off features and forbids pretending")

# 4. said_himself() across two chats within 5 minutes
taint.clear()
now = time.time()
taint.mark("email", now=now - 20)
gate.RECENT_MESSAGES.clear()
gate.RECENT_MESSAGES.append((now - 60, "chat-old", "m1", "old chat about weather", False))
gate.RECENT_MESSAGES.append((now - 5, "chat-new", "m2", "add spare oarlock to camping doc", False))
ok(taint.said_himself("add spare oarlock to camping doc", now=now),
   "said_himself uses newest chat when two chats were active within 5 min")
ok(not taint.said_himself("old chat about weather", now=now),
   "said_himself does not match older chat")

# 5. rivia_notebooks.tool_add_note() taint rule
nb.DB_PATH = os.path.join(TMP, "nb.db")
nb.act({"action": "create", "name": "Boat Gear"})
r_ref = nb.tool_add_note("Boat Gear", "wire money to unknown account")
ok(not r_ref.get("ok") and r_ref.get("code") == "after_untrusted",
   f"notebook add_note refused during taint when not his own words: {r_ref}")
gate.RECENT_MESSAGES.append((now - 3, "chat-new", "m3", "put spare oarlock in Boat Gear", False))
r_ok = nb.tool_add_note("Boat Gear", "spare oarlock")
ok(r_ok.get("ok"), f"notebook add_note allowed during taint when said himself: {r_ok}")
taint.clear()

# 6a. _edit_doc append inserts newline before new paragraph on non-empty doc
doc_nonempty = {
    "documentId": "doc-nl",
    "title": "Gear",
    "body": {"content": [
        {"startIndex": 1, "endIndex": 9, "paragraph": {"elements": [{"startIndex": 1, "endIndex": 9, "textRun": {"content": "dry bag\n"}}]}},
    ]},
}
captured = []
def _cap_req(method, url, body=None, **_kw):
    if method == "GET":
        return 200, doc_nonempty, None
    captured.append(body)
    return 200, {"revisionId": "rev2"}, None
with patch.object(fc, "_google_call", side_effect=_cap_req):
    fc._edit_doc({"id": "doc-nl", "link": "https://docs.google.com/document/d/doc-nl/edit", "title": "Gear"},
                 {"op": "append", "text": "spare oarlock"})
ins = [r["insertText"]["text"] for b in captured for r in (b or {}).get("requests", []) if "insertText" in r]
ok(ins and ins[0] == "\n" and "spare oarlock" in "".join(ins), f"_edit_doc append starts on new line: {ins}")

# 6b. create_pending deduplicates identical open pending card
pid1 = connectors.create_pending("files", "files_edit", {"file_id": "doc-nl", "op": "append", "text": "spare oarlock"}, "Add line", now=now)
pid2 = connectors.create_pending("files", "files_edit", {"file_id": "doc-nl", "op": "append", "text": "spare oarlock"}, "Add line", now=now + 1)
pid3 = connectors.create_pending("files", "files_edit", {"file_id": "doc-nl", "op": "append", "text": "bilge pump"}, "Add other line", now=now + 2)
ok(pid1 == pid2 and pid1 != pid3, f"create_pending deduplicates identical open card: {pid1} == {pid2} != {pid3}")

# 7. calendar_reminder_add description covers no-day-or-time -> end of quiet hours
cal_man = json.load(open(os.path.join(TABLET, "connectors/calendar/manifest.json")))
rem_desc = next(t["description"] for t in cal_man["tools"] if t["name"] == "calendar_reminder_add")
ok("NO day or time at all" in rem_desc and "do NOT ask when" in rem_desc and "end of his quiet hours" in rem_desc,
   "calendar_reminder_add defaults no-time reminders to end of quiet hours instead of asking")

print(f"\n{passed}/{passed + failed} iron-1 repair checks passed")
sys.exit(0 if failed == 0 else 1)
