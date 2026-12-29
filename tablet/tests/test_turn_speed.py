"""Timing, privacy and deadline checks using a simulated server and synthetic turns."""
import asyncio
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from unittest.mock import patch

import _paths
_paths.add_code_to_path()
tmp = tempfile.TemporaryDirectory()
os.environ.update(HOME=tmp.name, RIVIA_DIR=tmp.name, RIVIA_HOME=tmp.name, RIVIA_DOTDIR=tmp.name,
                  RIVIA_DB=tmp.name + "/auth.db", RIVIA_FAST_CONTEXT="1", RIVIA_BODY_COLLECTOR="0")
os.environ.pop("GEMINI_API_KEY", None)

from starlette.requests import Request
import rivia_turn_app as turns
import rivia_perf as perf


async def fetch(query, method="GET", private=False):
    req = Request(dict(type="http", method=method, path=turns.PATH, headers=[], query_string=query.encode()))
    req.state.is_private = private
    response = await turns.context(req)
    if response.background:
        await response.background()
    return json.loads(response.body)


async def parallel_checks():
    import rivia_plugins
    import rivia_speak
    import rivia_approval_feed
    import rivia_routines
    import threading

    # All three must reach the barrier without any of them blocking the event loop.
    barrier = threading.Barrier(3, timeout=3)
    order = []

    def count():
        barrier.wait()
        return 7

    def plugin(use, mark):
        assert use == ["day"] and not mark
        barrier.wait()
        return {"plugin": {"ok": True, "name": "day"}}

    async def actions(record):
        order.append(("actions", record))
        return []

    def talk(preview):
        order.append(("talk", preview))
        return {}

    with (patch.object(turns, "_run_line", return_value={}),
          patch.object(turns, "_run_memory", return_value={}),
          patch.object(turns, "_run_actions", side_effect=actions),
          patch.object(rivia_speak, "context", side_effect=talk),
          patch.object(rivia_approval_feed, "waiting_count", side_effect=count),
          patch.object(rivia_routines, "waiting_notes_count", side_effect=count),
          patch.object(rivia_plugins, "for_turn", side_effect=plugin)):
        out = await fetch("after=reading&use=day&timing=1")
        assert out["approvals_waiting"] == out["routine_notes_waiting"] == 7
        assert out["plugin"]["name"] == "day" and "plugins" in out["timing"]["ms"]
        assert order == [("actions", True), ("talk", False)]


async def checks():
    path = Path(tmp.name) / "turn-timing.db"
    query = "after=secret-id&timing=1"
    with patch.object(turns, "_run_line", return_value={"line": "secret-line"}), \
         patch.object(turns, "_run_memory", return_value={"text": "secret-memory", "ok": True}):
        assert "timing" not in await fetch(query, private=True)
        assert "timing" not in await fetch(query + "&preview=1")
        with patch.object(turns, "_run_actions", return_value=[]) as actions:
            assert "timing" not in await fetch(query, "HEAD")
            actions.assert_awaited_once_with(False)
        assert not path.exists()
        out = await fetch(query)
        report = out["timing"]
        assert report["outcome"] == "ok"
        assert {"total","memory","line","actions","notes","approvals","talk"} <= report["ms"].keys()
        assert all(0 <= ms <= report["ms"]["total"] for ms in report["ms"].values())
        with sqlite3.connect(path) as db:
            raw, = db.execute("select timing from turns").fetchone()
            assert "secret" not in raw and json.loads(raw) == report
        with patch.dict(os.environ, RIVIA_FAST_CONTEXT="0"):
            assert "timing" not in await fetch(query)
        with patch.object(turns, "_run_memory", side_effect=RuntimeError("secret-error")):
            assert (await fetch(query))["timing"]["outcome"] == "partial"
        assert "timing" not in await fetch("after=secret-id")
    await parallel_checks()
    with (patch.object(turns, "_run_line", return_value={}),
          patch.object(turns, "_run_memory", return_value={}),
          patch.object(turns, "_approvals", side_effect=RuntimeError("unavailable")),
          patch.object(turns, "_plugins", return_value=None),
          patch.object(turns, "_run_actions", return_value=[{"state": "done"}]) as claim):
        out = await fetch("after=decision&use=day&timing=1")
        assert out["actions"] == [{"state": "done"}] and out["approvals_waiting"] == 0
        assert not out["plugin"]["ok"] and claim.await_count == 1
        with patch.dict(os.environ, RIVIA_FAST_CONTEXT="0"):
            out = await fetch("after=rollback&use=day&timing=1")
            assert out["actions"] == [{"state": "done"}] and out["approvals_waiting"] == 0
            assert not out["plugin"]["ok"] and claim.await_count == 2
    turn = perf.Turn()
    with turn.tracking():
        await turn.measure("memory", asyncio.sleep(0.015))
    assert turn.report("ok")["ms"]["memory"] >= 12
    print("Anonymous stage timing, partial failure, privacy, preview, HEAD and rollback passed")


asyncio.run(checks())
tmp.cleanup()
