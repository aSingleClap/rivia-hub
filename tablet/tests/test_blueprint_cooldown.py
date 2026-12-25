"""Blueprint filing through the outside-text cooldown and its review markers."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

_TEMP = tempfile.TemporaryDirectory(prefix="rivia-blueprint-cooldown-")
_ROOT = Path(_TEMP.name)
(_ROOT / "rivia").mkdir()
(_ROOT / "dot").mkdir()
for _name in ("RIVIA_CONNECTORS_DIR", "RIVIA_APPS_DIR"):
    os.environ.pop(_name, None)
os.environ.update(
    HOME=str(_ROOT),
    RIVIA_DIR=str(_ROOT / "rivia"),
    RIVIA_DOTDIR=str(_ROOT / "dot"),
    RIVIA_DB=str(_ROOT / "auth.db"),
    RIVIA_ADMIN_TOKEN_PATH=str(_ROOT / "dot" / "admin.token"),
)

import _paths  # noqa: E402

_paths.add_code_to_path()

import rivia_agent_pause as agent_pause  # noqa: E402
import rivia_approval_feed as approvals  # noqa: E402
import rivia_builder as builder  # noqa: E402
import rivia_registry as registry  # noqa: E402
import rivia_taint as taint  # noqa: E402


class BlueprintCooldownTest(unittest.TestCase):
    BLUEPRINT = {
        "goal": "Connect to my bank so you can see my balance",
        "pieces": [{"type": "tool", "name": "bank_balance", "status": "to_build", "what": "Read my balance"}],
        "his_answers": "my balance, when I ask",
    }

    def setUp(self):
        taint.clear()
        self.addCleanup(taint.clear)
        db_dir = self.enterContext(tempfile.TemporaryDirectory(dir=_ROOT))
        self.enterContext(patch.object(builder, "db_path", return_value=os.path.join(db_dir, "builder.db")))
        self.enterContext(patch.object(builder, "_reuse_targets", return_value=[]))
        self.enterContext(patch.object(registry, "_check_rules_for_entry", return_value=None))

    def assert_mark(self, item, marked, source):
        self.assertIs(item["after_outside_text"], marked)
        self.assertEqual(item["outside_text_source"], source)

    def assert_filed_with_mark(self, marked, source):
        reply = registry.call_tool_guarded("request_blueprint", self.BLUEPRINT)
        self.assertTrue(reply["ok"], reply)
        request_id = reply["id"]
        # The mark comes from storage, independent of the current cooldown.
        taint.clear()
        self.assert_mark(builder.get_request(request_id), marked, source)

        own_requests = registry.call_tool_guarded("my_blueprints")
        self.assertEqual(own_requests[0]["id"], request_id)
        self.assert_mark(own_requests[0], marked, source)

        item = next(item for item in approvals.screen()["items"]
                    if item["kind"] == "blueprint" and item["id"] == request_id)
        self.assert_mark(item, marked, source)
        return item

    def test_tainted_blueprint_files_and_keeps_source(self):
        taint.mark("calendar")
        item = self.assert_filed_with_mark(True, "calendar")
        self.assertIn("Filed after reading outside text (calendar)", item["why"])

    def test_untainted_blueprint_has_no_source(self):
        self.assert_filed_with_mark(False, None)

    def test_other_requests_still_refused_while_tainted(self):
        # T247 A: after outside text these only file something that waits for Jordan; with no arguments they reach
        # their own argument check instead of the old after_untrusted refusal.
        taint.mark("calendar")
        for name in ("suggest_rule", "suggest_goal", "request_agent_job"):
            with self.subTest(tool=name):
                self.assertNotEqual(registry.call_tool_guarded(name).get("code"), "after_untrusted")

    def test_agent_pause_still_blocks_blueprint(self):
        taint.mark("calendar")
        with patch.object(agent_pause, "is_paused", return_value=True):
            reply = registry.call_tool_guarded("request_blueprint", self.BLUEPRINT)
        self.assertEqual(reply["code"], "agent_pause")
        self.assertEqual(builder.list_requests(), [])

    def test_description_allows_private_account_requests(self):
        description = registry.entry_by_name("request_blueprint").description
        self.assertIn(
            "You may file requests that touch Jordan's private accounts or data (a bank, health, messages); "
            "Jordan decides, and filing builds nothing.",
            description,
        )
        self.assertIn("Never include addresses, keys or other people's private details.", description)


if __name__ == "__main__":
    unittest.main()
