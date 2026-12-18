"""Confirm summaries describe the current outside-text source."""
import inspect
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

_TEMP = tempfile.TemporaryDirectory()
_ROOT = Path(_TEMP.name)
_RIVIA = _ROOT / "rivia"
_DOT = _ROOT / "dot"
_RIVIA.mkdir()
_DOT.mkdir()
os.environ.update(
    HOME=str(_ROOT),
    RIVIA_DIR=str(_RIVIA),
    RIVIA_DOTDIR=str(_DOT),
    RIVIA_DB=str(_ROOT / "auth.db"),
    RIVIA_ADMIN_TOKEN_PATH=str(_DOT / "admin.token"),
)

import _paths  # noqa: E402

_paths.add_code_to_path()

import rivia_connectors as connectors  # noqa: E402
import rivia_rules as rules  # noqa: E402
import rivia_taint as taint  # noqa: E402


class TaintLabelTest(unittest.TestCase):
    LABELS = {
        "calendar_invite": "(after reading your calendar) ",
        "email": "(after reading email) ",
        "notification": "(after reading a notification) ",
        "agent_answer": "(after reading an agent's answer) ",
        "routine_note": "(after reading a routine note) ",
        "maps": "(after reading Maps) ",
        "outside_text": "(after reading outside text) ",
    }
    SUMMARY = "Send the reply"

    def setUp(self):
        taint.clear()
        self.addCleanup(taint.clear)
        for name, value in (
            ("_in_practice_mode", False),
            ("unmet_reply", None),
            ("is_tool_unlocked", True),
            ("_missing_scopes_reply", None),
            ("_tool_mode", 1),
            ("create_pending", "pending-id"),
        ):
            self.enterContext(patch.object(connectors, name, return_value=value))
        self.enterContext(patch.object(rules, "evaluate", return_value={"allowed": True}))
        self.enterContext(patch.object(rules, "current_origin", return_value="chat"))

    def confirm_summary(self, summary=SUMMARY):
        def act():
            self.fail("The action should wait for confirmation")

        wrapped = connectors._make_tool_wrapper({
            "fn": act,
            "fn_sig": inspect.signature(act),
            "kind": "acts",
            "connector": "test_taint_label",
            "tool": "test_taint_label_send",
            "summary": summary,
            "summary_fn": lambda: summary,
        })
        reply = wrapped()
        self.assertEqual(reply["status"], "needs_confirm")
        connectors.create_pending.assert_called_with(
            "test_taint_label", "test_taint_label_send", {}, reply["summary"]
        )
        return reply["summary"]

    def test_current_source_labels(self):
        for source, prefix in self.LABELS.items():
            with self.subTest(source=source):
                taint.mark(source)
                self.assertEqual(self.confirm_summary(), prefix + self.SUMMARY)

    def test_default_and_fallback_sources(self):
        taint.mark()
        expected = self.LABELS["outside_text"] + self.SUMMARY
        self.assertEqual(self.confirm_summary(), expected)
        for source in ("unknown_source", "with_tests"):
            with self.subTest(source=source):
                taint.mark(source)
                self.assertEqual(self.confirm_summary(), expected)

    def test_existing_prefix_is_preserved(self):
        taint.mark("calendar_invite")
        for prefix in self.LABELS.values():
            with self.subTest(prefix=prefix):
                summary = prefix + self.SUMMARY
                self.assertEqual(self.confirm_summary(summary), summary)

    def test_untainted_summary(self):
        self.assertEqual(self.confirm_summary(), self.SUMMARY)


if __name__ == "__main__":
    unittest.main()
