"""Agent answer pause and ratings exclusion with isolated databases and a fake clock."""

import asyncio
from contextlib import closing
import importlib
import inspect
import json
import os
import tempfile
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import _paths

_IMPORT_TMP = tempfile.TemporaryDirectory()
_IMPORT_ROOT = os.path.join(_IMPORT_TMP.name, "rivia")
os.environ.update(HOME=_IMPORT_TMP.name, RIVIA_DIR=_IMPORT_ROOT, RIVIA_HOME=_IMPORT_ROOT)
_paths.add_code_to_path()

import rivia_agent_pause as pause
import rivia_connectors as connectors
import rivia_registry as registry
import rivia_rules as rules
import rivia_routines as routines
import rivia_skills as skills
import rivia_store as store
import rivia_tools as tools


class AgentPauseTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        root = os.path.join(tmp, "rivia")
        self.enterContext(patch.dict(os.environ, {"HOME": tmp, "RIVIA_DIR": root, "RIVIA_HOME": root}))
        self.enterContext(patch.object(store, "RIVIA_DIR", root))
        self.assertIn(Path(tmp).resolve(), Path(store.RIVIA_DIR).resolve().parents,
                      "Refusing to run with a store outside the test temp folder")
        self.now = 1_700_000_000

    def test_steps_expiry_and_restart(self):
        self.assertFalse(pause.is_paused(self.now))
        self.assertFalse(os.path.exists(routines.db_path()))
        for expected in (600, 900, 1050):
            pause.note_agent_answer(self.now)
            self.assertEqual(pause.remaining(self.now), expected)
        self.assertFalse(pause.is_paused(self.now + 1050))

        restarted = importlib.reload(pause)
        self.assertEqual(restarted.remaining(self.now), 1050)
        self.now += 3 * 86400
        restarted.note_agent_answer(self.now)
        self.assertEqual(restarted.remaining(self.now), 75)

    def test_cap(self):
        pause.note_agent_answer(self.now)
        # Seed an active window close to the cap to exercise the clamp exactly.
        with closing(routines._open_rw()) as con:
            state = {"ends_at": self.now + 1190, "next_step_s": 20}
            con.execute("update meta set value = ? where key = 'agent_pause'", (json.dumps(state),))
        pause.note_agent_answer(self.now)
        self.assertEqual(pause.remaining(self.now), 1200)
        self.assertEqual(pause.state()["next_step_s"], 10)

    def test_guards(self):
        self.enterContext(patch.object(pause, "NOW", lambda: self.now))
        pause.note_agent_answer(self.now)
        read = {"ok": True, "value": "read"}

        def body():
            return read

        refusal = {"ok": False, "code": "agent_pause",
                   "say": "I'm pausing my own actions for a few minutes after reading an agent's answer."}
        self.enterContext(patch.object(registry, "_check_rules_for_entry", return_value=None))
        for kind, expected in (("acts", refusal), ("reads", read)):
            entry = registry.ToolEntry("pause_probe", "", "Self", None, kind, 1, body,
                                       row={"action": "probe"})
            fixed = registry._wrap_entry_fn(entry, "app", ignore_switch=True, log_calls=False)
            self.assertEqual(fixed(), expected)

            async def run(arguments):
                return SimpleNamespace(structured_content=body())

            with patch.object(registry, "_switch_runs", return_value=True):
                row = registry._wrap_row_tool(SimpleNamespace(run=run), entry, "app")
                self.assertEqual(asyncio.run(row.run({})).structured_content, expected)

        self.enterContext(patch.object(connectors, "unmet_reply", return_value=None))
        self.enterContext(patch.object(connectors, "is_tool_unlocked", return_value=True))
        self.enterContext(patch.object(connectors, "_missing_scopes_reply", return_value=None))
        self.enterContext(patch.object(connectors, "_tool_mode", return_value=2))
        import rivia_action_gate as _gate   # this test is about the pause: the fixture counts as a reviewed tool
        self.enterContext(patch.object(_gate, "_reviewed", return_value=True))
        self.enterContext(patch.object(_gate, "_hard", return_value=False))
        self.enterContext(patch.object(rules, "evaluate", return_value={"allowed": True}))
        with patch.object(connectors, "_run_tool_body", return_value=(read, None)) as run_body:
            runner = {"fn": body, "fn_sig": inspect.signature(body), "kind": "acts",
                      "connector": "fixture", "tool": "pause_probe", "summary": "Fixture action",
                      "summary_fn": lambda: "Fixture action"}
            reply = connectors._make_tool_wrapper(runner)()
            self.assertEqual(reply["status"], "needs_confirm")
            self.assertTrue(reply["confirm_id"])
            run_body.assert_not_called()
            self.assertEqual(connectors._make_tool_wrapper({**runner, "kind": "reads"})(), read)
            self.now += 600
            self.assertEqual(connectors._make_tool_wrapper(runner)(), read)

    def test_agent_origin_leaves_scores_and_counts_unchanged(self):
        tool = "pause_probe"
        since = self.now - 60
        self.enterContext(patch.object(tools, "_now_iso", lambda: datetime.fromtimestamp(
            self.now).astimezone().isoformat()))
        self.enterContext(patch.object(skills, "tool_names", return_value={tool}))
        import rivia_trust as _trust   # T155: an acting connector tool must be on the reviewed list to run on a tap
        self.enterContext(patch.object(_trust, "REVIEWED_ACTING_TOOLS",
                                       dict(_trust.REVIEWED_ACTING_TOOLS, fixture=frozenset({tool}))))
        self.enterContext(patch.object(connectors, "code_hash", return_value="fixture-code"))   # T155 round 3: card tied to code
        logged = tools.log_fixed(lambda: {"ok": True}, door="app", name=tool)
        runner = {"connector": "fixture", "kind": "acts", "fn_sig": inspect.Signature()}
        self.enterContext(patch.dict(connectors._TOOL_RUNNERS, {tool: runner}))
        self.enterContext(patch("rivia_toggles.runs", return_value=True))
        self.enterContext(patch.object(connectors, "unmet_reply", return_value=None))
        self.enterContext(patch.object(connectors, "is_tool_unlocked", return_value=True))
        self.enterContext(patch.object(connectors, "_run_tool_body", return_value=({"ok": True}, None)))

        with closing(store.connect("body", skills.SCHEMA)) as con:
            def ratings():
                skills._from_tools(con, since, self.now)
                skills._accuracy(con, since, self.now)
                return (skills.compute(con, self.now, readonly=True),
                        con.execute("select * from skill_evidence").fetchall(),
                        con.execute("select * from skill_attempts").fetchall())

            before = ratings()
            with rules.origin_context("agent"):
                self.assertEqual(rules.current_origin(), "agent")
                logged()
                pid = connectors.create_pending("fixture", tool, {}, "Fixture action", now=self.now)
            status, reply = connectors.decide_pending(pid, "confirm", door="app_button", now=self.now)
            self.assertEqual((status, reply.get("state")), (200, "confirmed"))
            self.assertEqual(ratings(), before)

            logged()
            after = ratings()
            self.assertEqual(len(after[1]), len(before[1]) + 1)
            self.assertEqual(len(after[2]), len(before[2]) + 1)

            with rules.origin_context("chat"):
                pid = connectors.create_pending("fixture", tool, {}, "Fixture action", now=self.now)
            status, reply = connectors.decide_pending(pid, "confirm", door="app_button", now=self.now)
            self.assertEqual((status, reply.get("state")), (200, "confirmed"))
            skills._accuracy(con, since, self.now)
            self.assertEqual(con.execute("select tool from skill_attempts where ref = ?",
                                         ("card:" + pid,)).fetchone(), (tool,))


if __name__ == "__main__":
    unittest.main()
