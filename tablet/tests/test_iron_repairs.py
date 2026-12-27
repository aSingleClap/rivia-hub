#!/usr/bin/env python3
"""Unit tests for the iron-1 repairs (T247), verified through the REAL MCP door."""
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

# 1. Real MCP door tests for hand_off, suggest_goal, check_my_plan
from mcp.server.mcpserver import MCPServer
mcp = MCPServer("test-mcp-door")
mcp.tool()(registry.hand_off)
mcp.tool()(registry.suggest_goal)
mcp.tool()(registry.check_my_plan)

tools_map = {t.name: t.input_schema for t in asyncio.run(mcp.list_tools())}
ho_schema = json.dumps(tools_map["hand_off"])
ok("args_json" in ho_schema and '"args"' in ho_schema and '"tool"' in ho_schema and "thinking_only" in ho_schema,
   "MCP hand_off schema exposes step fields (tool, args, args_json, argsCode, reason, skill, thinking_only)")

# Call hand_off through the REAL MCP door with args, args_json, and argsCode and verify ZERO fields dropped!
captured_jobs = []
def _cap_ho(job_list):
    captured_jobs.append(job_list)
    return {"ok": True, "cleaned": handoff._clean_jobs(job_list)}

with patch.object(handoff, "hand_off", side_effect=_cap_ho):
    asyncio.run(mcp.call_tool("hand_off", {"jobs": [
        {"name": "j-args", "steps": [{"tool": "calendar.my_tools", "args": {"start_date": "2026-12-25"}}]},
        {"name": "j-argsjson", "steps": [{"tool": "my_tools", "args_json": '{"start_date": "2026-12-26"}'}]},
        {"name": "j-argscode", "steps": [{"tool": "my_tools", "argsCode": '{"start_date": "2026-12-27"}'}]},
        {"name": "j-think", "thinking_only": True, "steps": [{"reason": "think of ten names for my boat"}]},
    ]}))

ok(len(captured_jobs) == 1, "MCP hand_off invoked underlying handoff")
jlist = captured_jobs[0]
cleaned = handoff._clean_jobs(jlist)
ok(cleaned[0][1][0] == {"tool": "my_tools", "args": {"start_date": "2026-12-25"}},
   f"MCP door preserves dict args & strips prefix: {cleaned[0][1][0]}")
ok(cleaned[1][1][0] == {"tool": "my_tools", "args": {"start_date": "2026-12-26"}},
   f"MCP door preserves args_json: {cleaned[1][1][0]}")
ok(cleaned[2][1][0] == {"tool": "my_tools", "args": {"start_date": "2026-12-27"}},
   f"MCP door preserves argsCode: {cleaned[2][1][0]}")
ok(cleaned[3][0] == "j-think" and cleaned[3][1][0] == {"reason": "think of ten names for my boat"},
   f"MCP door allows thinking_only=true reason-only job: {cleaned[3]}")

# Without thinking_only=true, reason-only job is refused
try:
    handoff._clean_jobs([{"name": "empty", "steps": [{"reason": "just think"}]}])
    ok(False, "handoff._clean_jobs should reject reason-only job without thinking_only")
except ValueError as exc:
    ok("thinking_only" in str(exc).lower() and "reading tool step" in str(exc).lower(),
       f"handoff._clean_jobs rejects reason-only job with helpful message: {exc}")

# Call check_my_plan through the REAL MCP door and verify args and when survive intact!
import rivia_rules as rules
captured_plan = []
def _cap_eval(steps, **kw):
    captured_plan.append(steps)
    return {"allowed": True}
with patch.object(rules, "evaluate", side_effect=_cap_eval):
    asyncio.run(mcp.call_tool("check_my_plan", {"steps": [
        {"tool": "calendar_list_events", "args": {"start_date": "2026-12-25"}, "when": "2026-12-25T10:00"}
    ]}))
ok(captured_plan and captured_plan[0][0].get("args") == {"start_date": "2026-12-25"}
   and captured_plan[0][0].get("when") == "2026-12-25T10:00",
   f"MCP check_my_plan preserves args and when: {captured_plan}")

# 2. Meta-tool descriptions: check exact scopes
for name in ("my_tools", "my_recent_tool_use", "check_my_plan"):
    desc = (registry.entry_by_name(name).description or "").lower()
    ok("never before doing what he asked for" in desc and "already checks every rule" in desc,
       f"meta-tool {name} warns not to call before acting")

search_desc = registry.entry_by_name("search_rules").description.lower()
ok("already checks every rule" in search_desc
   and ("only search when jordan asks about rules, asks to move them into a plugin draft, "
        "or asks to take back a waiting suggestion.") in search_desc,
   "search_rules limits lookup to questions about rules, rule moves, and taking back waiting suggestions")

for name in ("my_skills", "read_skill"):
    desc = (registry.entry_by_name(name).description or "").lower()
    ok("only when the job looks like one he has written instructions for" in desc
       and "only when jordan asks about it directly" not in desc,
       f"skill tool {name} uses skill-specific guidance")

sr_desc = (registry.entry_by_name("suggest_rule").description or "").lower()
ok("only when jordan asks about it directly" not in sr_desc,
   "suggest_rule does NOT forbid suggesting rules")

# 3. switched_off_clause() names exact app screens, and her self-description no longer carries that sentence
import rivia_toggles as toggles
clause = registry.self_facts_tools_clause()
off = registry.switched_off_clause()
ok("Off right now" not in clause and "Switched off right now" not in clause,
   f"self_facts_tools_clause no longer carries the switched-off sentence")
ok(off.startswith("Off right now: ")
   and "deep research (Settings -> What she can use -> Deep research)" in off
   and "health data (Settings -> What she can use -> Health data)" in off
   and "coding jobs (Activity -> Approvals -> Coding helpers)" in off
   and "never pretend" in off,
   f"switched_off_clause names exact app screens for default-off features")
with patch.object(toggles, "runs", return_value=False):
    off_all = registry.switched_off_clause()
ok("notebooks (Notebooks)" in off_all and "triggers (Settings -> Speaking up -> Triggers)" in off_all,
   f"switched_off_clause names exact app screens for notebooks & triggers when off")
class _Listed:
    def __init__(self, name):
        self.name = name
with patch.object(toggles, "runs", return_value=True), \
     patch.object(registry, "listed_entries",
                  return_value=[_Listed(n) for n in ("calendar_list_events", "gmail_check_important",
                                                     "maps_travel_time", "files_list", "scripts_list")]):
    off_none = registry.switched_off_clause()
ok(off_none == "", f"switched_off_clause is empty when nothing is switched off: {off_none!r}")

# 3b. context_view: the "Off right now" line is its own piece after her self-facts, only from 6000 units up,
#     and only when it fits in what is left, so nothing else moves or gets cut.
import rivia_memory as memory
import rivia_memory_app as mapp
toggles.set_switch("l9", True, door="app_button")
_now = time.time()
mcon = memory.memory_open()
for i in range(40):
    mcon.execute("insert into memories(kind, text, about, happened, confidence, status, created_at, updated_at) "
                 "values ('fact', ?, 'jordan', '', 0.9, 'active', ?, ?)",
                 ("Jordan detail number %d: " % i + "x" * 200, _now - 3600, _now - 3600))
for i in range(10):
    mcon.execute("insert into memories(kind, text, about, happened, confidence, status, created_at, updated_at) "
                 "values ('self', ?, 'rivia', '', 0.9, 'active', ?, ?)",
                 ("Self note %d: " % i + "y" * 150, _now - 3600, _now - 3600))
mcon.commit()
mcon.close()
small = {lim: mapp.context_view(record=False, limit=lim)["text"] for lim in (None, 4000, 5999)}
ok(all("Off right now" not in t for t in small.values()),
   "below 6000 units (older apps, no mem_max or 4000) the block has no Off right now line")
ok(small[None] == small[4000], "no mem_max and mem_max=4000 give the same block")
ok(small[4000].startswith(mapp.self_facts()), "at 4000 her self-facts are first and unchanged")
wide = mapp.context_view(record=False, limit=8000)["text"]
pieces = wide.split("\n\n")
ok(registry.switched_off_clause() and len(pieces) > 1 and pieces[-1] == registry.switched_off_clause()
   and pieces[0] == mapp.self_facts(),
   "at 8000 the Off right now line is its own piece after her self-facts (last, order of the rest kept)")
without = "\n\n".join(pieces[:-1])
room_before = 8000 - mapp._units(without)
ok(mapp._units(registry.switched_off_clause()) + 2 <= room_before, "at 8000 the line only used room that was left")
mem_lines = [ln for ln in without.split("\n") if ln.startswith("- ")]
ok(mem_lines and all(ln in wide for ln in mem_lines), "at 8000 every memory line is still there with the Off right now line")
ok(mapp._units(wide) <= 8000, "at 8000 the whole block stays within 8000 units")
# Dec 25: how she finds the weather ("I can't check the live weather", his live call) stands right behind "Right now: ...", by the same rule.
import rivia_context as situation
hint = situation.TOWN_HINT
ok(hint in pieces[1] and pieces[1].startswith("Right now: ") and pieces[1].endswith(hint), "at 8000 the weather hint stands behind the Right now line: %r" % pieces[1][-140:])
ok(all(hint not in t for t in small.values()), "below 6000 units it isn't there: it never costs a memory")
with patch.object(situation, "TOWN_HINT", " " + "w" * 9000):
    ok(mapp.context_view(record=False, limit=8000)["text"] == wide.replace(hint, ""), "no room left for it: everything else is exactly as it was")
with patch.object(situation, "situation_line", return_value=""):
    ok(hint.strip() not in mapp.context_view(record=False, limit=8000)["text"], "no Right now line (sensing off): no hint")
# When the room left is too small for the line, the block is exactly what it would be without it.
with patch.object(registry, "switched_off_clause", return_value=""):
    wide_without = mapp.context_view(record=False, limit=8000)["text"]
ok(without == wide_without, "at 8000 the rest of the block is exactly the block without the Off right now line")
tight_lim = mapp._units(wide_without) + 10
if tight_lim >= 6000:
    tight = mapp.context_view(record=False, limit=tight_lim)["text"]
    base_tight = None
    with patch.object(registry, "switched_off_clause", return_value=""):
        base_tight = mapp.context_view(record=False, limit=tight_lim)["text"]
    ok(tight == base_tight, "when the line would not fit in the room left, the block is unchanged (%d units)" % tight_lim)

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
   "notebook add_note refused during taint when not his own words")
gate.RECENT_MESSAGES.append((now - 3, "chat-new", "m3", "put spare oarlock in Boat Gear", False))
r_ok = nb.tool_add_note("Boat Gear", "spare oarlock")
ok(r_ok.get("ok"), "notebook add_note allowed during taint when said himself")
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
ok(pid1 == pid2 and pid1 != pid3, "create_pending deduplicates identical open card")

# 7. calendar_reminder_add description covers no-day-or-time -> end of quiet hours
cal_man = json.load(open(os.path.join(TABLET, "connectors/calendar/manifest.json")))
rem_desc = next(t["description"] for t in cal_man["tools"] if t["name"] == "calendar_reminder_add")
ok("NO day or time at all" in rem_desc and "do NOT ask when" in rem_desc and "end of his quiet hours" in rem_desc,
   "calendar_reminder_add defaults no-time reminders to end of quiet hours instead of asking")

# 8. T247: my_talk_queue tells her what to do with what waits, and says plainly when nothing is waiting
tq_entry = next(e for e in registry.all_entries() if e.name == "my_talk_queue")
tq_desc = tq_entry.description.lower()
ok(all(w in tq_desc for w in ("every time, name and date", "good morning", "first event and its time",
                              "promise that's due", "the topic", "never leave one out")),
   "my_talk_queue description: tell him each one with every time, name and date; a good morning with first event and its time, the promise due and the topic; never leave one out")
ok(all(w in tq_desc for w in ("never call it a check-in", "a queue", "an item", "never say 'check in'",
                              "only tell him what is in this answer", "cut off")),
   "my_talk_queue description: never call it a check-in, a queue or an item")
with patch.object(registry, "my_talk_queue", return_value=[]):
    empty_door = registry.call_tool_guarded("my_talk_queue", {})
    empty_direct = registry.my_talk_queue()
ok(isinstance(empty_door, dict) and empty_door.get("result") == []
   and empty_door.get("say") == "Nothing is waiting. Tell him so; don't make anything up.",
   "my_talk_queue on the door with nothing waiting returns result=[] plus the plain 'Nothing is waiting' line")
ok(empty_direct == [], "registry.my_talk_queue() still returns the plain empty list for code that reads the list")
waiting_rows = [{"id": 7, "topic": "Morning check-in: First up: Dentist at 10:30 AM", "source": "reminder"}]
with patch.object(registry, "my_talk_queue", return_value=waiting_rows):
    full_door = registry.call_tool_guarded("my_talk_queue", {})
ok(full_door == {"result": waiting_rows},
   "my_talk_queue on the door returns {\"result\": rows} (a dict, never a bare list) while something waits")

# 9. T247 (PR 182 fix): every tool on the real MCP door answers with structuredContent that is an object,
#    the only shape the phone app accepts (TabletMcpClient.extractStructuredContent: structuredContent if it is an
#    object, else a content text that starts with "{"; anything else is "Missing structuredContent").
import inspect
from fastmcp import FastMCP, Client
import rivia_connectors as _connectors
_connectors.load_all()


def app_extract_structured_content(result):
    """The app's reading, exactly: TabletMcpClient.extractStructuredContent (v120 to v122)."""
    sc = result.get("structuredContent")
    if isinstance(sc, dict):
        return sc
    for item in result.get("content") or []:
        if not isinstance(item, dict):
            continue
        text = (item.get("text") or "").strip()
        if text.startswith("{"):
            try:
                v = json.loads(text)
            except ValueError:
                continue
            if isinstance(v, dict):
                return v
    return None


def sim_old_reading(result):
    """How rivia-talk's supervisor read an answer before: json.loads of the joined text, so a bare list got through."""
    out = result.get("structuredContent")
    if out is None:
        texts = [c.get("text", "") for c in result.get("content") or [] if c.get("type") == "text"]
        try:
            out = json.loads("".join(texts))
        except Exception:  # noqa: BLE001
            out = {"text": "".join(texts)}
    return out


door = FastMCP("t247-structured-door")
registry.install_on(door, door="app")
door_tools = {t.name: t for t in asyncio.run(door._list_tools())}
registry_names = [e.name for e in registry.all_entries()]
ok(len(registry_names) >= 32 and set(registry_names) <= set(door_tools),
   f"every tool in the registry ({len(registry_names)}) is installed on the MCP door ({len(door_tools)} installed)")


async def _call_raw(name, args):
    async with Client(door) as c:
        r = await c.call_tool_mcp(name, args)
        return r.model_dump(by_alias=True, mode="json")


bad_schema, bad_return, called, bad_call = [], [], [], []
for name in registry_names:
    t = door_tools.get(name)
    if t is None:
        bad_schema.append(name + " (not installed)")
        continue
    schema = t.output_schema
    if not (isinstance(schema, dict) and schema.get("type") == "object"):
        bad_schema.append(name)
    entry = registry.entry_by_name(name)
    if (t.parameters or {}).get("required") or []:
        # Tools with arguments: the declared return type decides whether FastMCP sends structuredContent.
        if entry is not None and entry.fn is not None:
            if inspect.signature(entry.fn).return_annotation is inspect.Signature.empty:
                bad_return.append(name)
        continue
    called.append(name)
    try:
        raw = asyncio.run(_call_raw(name, {}))
    except Exception as ex:  # noqa: BLE001
        bad_call.append(f"{name} (raised {type(ex).__name__})")
        continue
    if not isinstance(raw.get("structuredContent"), dict) or app_extract_structured_content(raw) is None:
        bad_call.append(name)

# my_talk_queue again while something waits: this is the case that came back as a bare list
waiting_rows2 = [{"id": 8, "topic": "Morning check-in: First up: Dentist at 10:30 AM", "source": "reminder"}]
with patch.object(registry, "my_talk_queue", return_value=waiting_rows2):
    raw_full = asyncio.run(_call_raw("my_talk_queue", {}))
with patch.object(registry, "my_talk_queue", return_value=[]):
    raw_empty = asyncio.run(_call_raw("my_talk_queue", {}))

ok(not bad_schema, "every registry tool declares an output schema that is an object"
   + (f" (bad: {bad_schema})" if bad_schema else ""))
ok(not bad_return, "every registry tool with arguments declares a return type"
   + (f" (missing: {bad_return})" if bad_return else ""))
ok(len(called) >= 10 and not bad_call,
   f"every registry tool without arguments ({len(called)} called through the real MCP door) answers with "
   "structuredContent that is an object, which the app accepts" + (f" (bad: {bad_call})" if bad_call else ""))
ok(isinstance(raw_full.get("structuredContent"), dict) and raw_full["structuredContent"] == {"result": waiting_rows2}
   and app_extract_structured_content(raw_full) == {"result": waiting_rows2},
   "my_talk_queue through the real MCP door, something waiting: structuredContent {\"result\": rows}, accepted by the app")
ok(isinstance(raw_empty.get("structuredContent"), dict)
   and raw_empty["structuredContent"] == {"result": [], "say": registry.NOTHING_WAITING_SAY},
   "my_talk_queue through the real MCP door, nothing waiting: structuredContent {\"result\": [], \"say\": ...}")
ok((door_tools["my_talk_queue"].output_schema or {}).get("type") == "object",
   "my_talk_queue declares an object output schema on the door")

# The app refuses what the old simulated phone let through: a bare list as text, no structuredContent.
bare_list = {"content": [{"type": "text", "text": json.dumps(waiting_rows2)}], "isError": False}
ok(app_extract_structured_content(bare_list) is None and isinstance(sim_old_reading(bare_list), list),
   "a bare list answer (no structuredContent) is refused by the app's reading, though the old simulated phone read it")
ok(app_extract_structured_content({"content": [], "structuredContent": waiting_rows2}) is None,
   "structuredContent that is a list is refused by the app's reading")
ok(app_extract_structured_content({"content": [{"type": "text", "text": "{\"ok\": true}"}]}) == {"ok": True},
   "a content text that starts with { is accepted by the app's reading, as in the app")

print(f"\n{passed}/{passed + failed} iron-1 repair checks passed")
sys.exit(0 if failed == 0 else 1)
