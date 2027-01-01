"""End-to-end: the real MCP server behind the bearer gate, over HTTP (the app door).
Runs on a spare local port with throwaway secrets; never touches ~/rivia or ~/.rivia.
    python test_public_e2e.py
"""
import asyncio, os, secrets, socket, sys, tempfile, threading, time

_tmp = tempfile.mkdtemp()
os.environ.update(RIVIA_DIR=os.path.join(_tmp, "rivia"),
                  RIVIA_DOTDIR=_tmp,
                  RIVIA_DB=os.path.join(_tmp, "e2e.db"),
                  RIVIA_ISSUER="https://mcp.rivia.observer",
                  RIVIA_JWT_KEY=secrets.token_hex(32),
                  RIVIA_SIGNIN_CHECK="0")
import _paths  # tests/_paths.py: the one place tests learn where the code is
_paths.add_code_to_path()
import urllib.error, urllib.request
import uvicorn
import rivia_auth as ra
import rivia_server as rs
from fastmcp import Client


def ok(cond, label): assert cond, label; print("  ok ·", label)


with socket.socket() as s:
    s.bind(("127.0.0.1", 0)); PORT = s.getsockname()[1]
server = uvicorn.Server(uvicorn.Config(rs.public_app(), host="127.0.0.1", port=PORT, log_level="warning"))
threading.Thread(target=server.run, daemon=True).start()
for _ in range(100):
    if server.started: break
    time.sleep(0.05)
BASE = f"http://127.0.0.1:{PORT}"
URL = BASE + "/rivia/v1/mcp"
token = ra.mint_door_token("app")["token"]


def status_of(url, data=b"{}", method="POST"):
    try:
        urllib.request.urlopen(urllib.request.Request(url, data=data, method=method), timeout=5)
        return 200
    except urllib.error.HTTPError as e:
        return e.code


async def main():
    ok(status_of(URL) == 401, "no token on /rivia/v1/mcp -> 401")
    ok(status_of(BASE + "/mcp") == 404, "the bot door /mcp is gone -> 404")
    ok(status_of(BASE + "/hub/v1/mcp") == 401 and status_of(BASE + "/phone/v1/screens/trust", data=None, method="GET") == 401,
       "no token on /hub/v1/mcp or /phone/v1/screens/trust -> 401")
    ok(status_of(BASE + "/phone/v1/login", data=b"not json") == 400, "POST /phone/v1/login is open and answers (400 for junk)")
    ok(status_of(BASE + "/health", data=None, method="GET") == 200, "/health is open")
    async with Client(URL, auth=token) as client:
        names = {t.name for t in await client.list_tools()}
        ok(names == {
            "check_myself", "my_tools", "my_recent_tool_use", "my_skills", "read_skill",
            "check_my_plan", "search_rules", "suggest_rule", "suggest_goal", "request_blueprint", "my_blueprints",
            "request_agent_job", "my_agent_jobs",
            "my_routine_notes", "my_mail_rules", "set_mail_rule", "my_talk_queue", "checkin_evidence", "my_triggers", "suggest_trigger", "add_trigger", "my_followups", "track_promise", "close_followup", "my_activity", "hand_off", "my_handoffs", "my_notebooks", "search_notebook", "add_note", "my_plugins", "plugin_parts", "my_plugin_drafts", "change_plugin_draft",
        }, f"tools/list through the gate lists exactly Rivia's fifteen built-in tools: {sorted(names)}")
        ok(not ({"get_tablet_battery", "hub_status", "list_tools", "list_calls", "health_status"} & names),
           "old five tool names are gone from Rivia's door")
        ok(not ({"ask_bot", "check_reply", "post_reply", "set_setting", "restart_server",
                 "status", "doors", "calls", "restart"} & names),
           "no bot tools and no hub tools on Rivia's door")
        res = await client.call_tool("check_myself", {}, raise_on_error=False)
        data = res.structured_content or {}
        ok(data.get("ok") is True and data.get("device") == "Galaxy Tab S7+", f"tool call through the gate: {data}")
    # Refactor piece 4: the app token on the other doors
    def with_token(url, tok, method="POST", data=b"{}"):
        req = urllib.request.Request(url, data=data, method=method, headers={"authorization": "Bearer " + tok})
        try:
            return urllib.request.urlopen(req, timeout=5).status
        except urllib.error.HTTPError as e:
            return e.code
    ok(with_token(BASE + "/hub/v1/mcp", token) == 403,
       "the app token is refused on /hub/v1/mcp (403)")
    ok(with_token(BASE + "/phone/v1/screens/trust", token, "GET", None) == 200, "the app token opens /phone/v1/screens/trust")
    accepted = False
    try:
        async with Client(URL, auth=token[:-4] + "AAAA") as client:
            await client.list_tools()
            accepted = True
    except Exception:
        pass
    ok(not accepted, "tampered token rejected over real HTTP")

asyncio.run(main())
server.should_exit = True
print("\nE2E PASS")
