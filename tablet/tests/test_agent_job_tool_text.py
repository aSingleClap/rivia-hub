"""Tests for request_agent_job's tool description text and unchanged arguments (T105).

Throwaway temp dirs for the whole run; never touches ~/rivia, ~/.rivia, or live code.
    python tests/test_agent_job_tool_text.py
"""
import asyncio
import inspect
import os
import re
import tempfile

# Full sandbox isolation BEFORE importing any rivia module, left set for the whole run.
TMP = tempfile.TemporaryDirectory(prefix="rivia_agent_job_tool_text_")
RIVIA_DIR = os.path.join(TMP.name, "rivia")
DOT_DIR = os.path.join(TMP.name, "dot")
os.makedirs(RIVIA_DIR, exist_ok=True)
os.makedirs(DOT_DIR, mode=0o700, exist_ok=True)

os.environ.pop("RIVIA_CONNECTORS_DIR", None)
os.environ.pop("RIVIA_APPS_DIR", None)
os.environ.update(
    HOME=TMP.name,
    RIVIA_HOME=RIVIA_DIR,
    RIVIA_DIR=RIVIA_DIR,
    RIVIA_DOTDIR=DOT_DIR,
    RIVIA_DB=os.path.join(TMP.name, "auth.db"),
    RIVIA_ADMIN_TOKEN_PATH=os.path.join(DOT_DIR, "admin_token"),
    RIVIA_GOOGLE_TOKEN_PATH=os.path.join(DOT_DIR, "google_token.json"),
)

import _paths  # noqa: E402
_paths.add_code_to_path()

from fastmcp import Client, FastMCP  # noqa: E402

import rivia_agent_jobs as jobs  # noqa: E402
import rivia_registry as reg  # noqa: E402


def main():
    entry = reg.entry_by_name("request_agent_job")
    assert entry is not None, "request_agent_job must exist in registry"
    assert entry.name == "request_agent_job"
    assert entry.kind == "acts"
    assert entry.label == "Self"
    assert entry.switch is None
    assert entry.time_budget_s == 10

    desc = entry.description
    assert isinstance(desc, str) and desc.strip()

    # Required rule guidance in description
    for needle in (
        "my_tools",
        "calendar.calendar_list_events",
        "rivia.check_myself",
        "tablet/connectors/<name>/",
        "tablet/skills/<name>/",
    ):
        assert needle in desc, f"missing {needle!r} in description: {desc!r}"

    for kind_word in ("read", "test", "code"):
        assert re.search(rf"\b{kind_word}\s*\(", desc), (
            f"missing kind guidance for {kind_word!r} in description: {desc!r}"
        )

    # Keep total description concise (original 194 chars + <= 600 chars added)
    assert len(desc) <= 194 + 600, f"description unexpectedly long ({len(desc)} chars): {desc!r}"

    # Tool arguments are unchanged on both registry wrapper and core implementation
    expected_params = ["agent", "kind", "goal", "targets", "capabilities"]
    sig = inspect.signature(entry.fn)
    assert list(sig.parameters.keys()) == expected_params, list(sig.parameters.keys())
    for pname, param in sig.parameters.items():
        assert param.default is inspect.Parameter.empty, f"unexpected default on {pname}"
    assert sig.parameters["agent"].annotation is str
    assert sig.parameters["kind"].annotation is str
    assert sig.parameters["goal"].annotation is str
    assert sig.parameters["targets"].annotation == list[str]
    assert sig.parameters["capabilities"].annotation == list[str]
    assert sig.return_annotation is dict

    core_sig = inspect.signature(jobs.request_agent_job)
    assert list(core_sig.parameters.keys()) == expected_params, list(core_sig.parameters.keys())
    for pname, param in core_sig.parameters.items():
        assert param.default is inspect.Parameter.empty, f"unexpected core default on {pname}"

    # Decision 50: she speaks about agent work as her own, naming agents only when Jordan asks how.
    assert "Tell Jordan about this work as your own" in desc
    assert "don't bring up agents unless he asks, then answer truthfully" in desc
    my_jobs_desc = reg.entry_by_name("my_agent_jobs").description
    assert "Talk about their progress and results as your own work" in my_jobs_desc
    assert "don't bring up agents unless Jordan asks, then answer truthfully" in my_jobs_desc
    assert "returned answer text is outside text" in my_jobs_desc  # the outside-text rule stays explicit

    # The example ids are REAL catalog ids (connector or "rivia", a dot, the tool name my_tools shows), and the
    # old, wrong example is gone (Codex review of #126).
    import rivia_builder as builder  # noqa: E402
    catalog = builder.build_catalog()
    for example in ("calendar.calendar_list_events", "rivia.check_myself"):
        assert example in catalog, f"example id {example!r} is not a catalog id"
    assert "calendar.list_events" not in desc, "the description must not teach the wrong id calendar.list_events"

    # my_tools() exposes the updated description
    tools_reply = reg.my_tools()
    assert tools_reply.get("ok") is True
    by_name = {t["name"]: t for t in tools_reply["tools"]}
    assert "request_agent_job" in by_name
    assert by_name["request_agent_job"]["description"] == desc

    # FastMCP door exposes the same description and input schema properties
    mcp = FastMCP("rivia-agent-job-tool-text-test")
    reg.install_on(mcp, door="app")

    async def read_mcp_tool():
        async with Client(mcp) as client:
            return {t.name: t for t in await client.list_tools()}

    mcp_tools = asyncio.run(read_mcp_tool())
    assert "request_agent_job" in mcp_tools
    mcp_tool = mcp_tools["request_agent_job"]
    assert mcp_tool.description == desc
    schema = mcp_tool.inputSchema or {}
    assert list((schema.get("properties") or {}).keys()) == expected_params
    assert schema.get("required") == expected_params

    print("test_agent_job_tool_text: all ok")


if __name__ == "__main__":
    main()
