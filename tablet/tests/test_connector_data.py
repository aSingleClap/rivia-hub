"""Regression tests for Phase 1 connector data compatibility."""

import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import _paths

_paths.add_code_to_path()

# Temp paths for the WHOLE run, set before any rivia import (WORKER-RULES test isolation): code that reads these
# variables at call time must never see the live ~/rivia. Inherited folder overrides are removed.
TMP = tempfile.mkdtemp(prefix="rivia-connector-data-")
for _name in ("RIVIA_CONNECTORS_DIR", "RIVIA_APPS_DIR", "RIVIA_CONNECTORS", "RIVIA_APPS", "RIVIA_HOME"):
    os.environ.pop(_name, None)
os.environ.update(
    HOME=TMP,
    RIVIA_DIR=os.path.join(TMP, "rivia"),
    RIVIA_DOTDIR=os.path.join(TMP, "dot"),
    RIVIA_DB=os.path.join(TMP, "auth.db"),
    RIVIA_ADMIN_TOKEN_PATH=os.path.join(TMP, "dot", "admin.token"),
)

import rivia_connector_compat as compat  # noqa: E402
import rivia_connectors as connectors  # noqa: E402
import rivia_paths  # noqa: E402
import rivia_store as store  # noqa: E402
import rivia_toggles  # noqa: E402  (decide_pending imports this on first use)
import rivia_tools  # noqa: E402

assert os.path.realpath(store.RIVIA_DIR).startswith(os.path.realpath(TMP)), store.RIVIA_DIR


# Legacy schema from main 04ca2c5, including the indexes that follow a rename.
LEGACY_SCHEMA = """
create table app_pending(
    id text primary key, app text not null, tool text not null,
    args_json text not null, summary text not null, created_at real not null,
    expires_at real not null, state text not null, result_json text, decided_at real,
    reported_at real, started_at real, origin text default 'chat'
);
create index app_pending_state on app_pending(state, expires_at);
create index app_pending_created on app_pending(created_at);
"""


class ConnectorDataTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(store, "RIVIA_DIR", str(self.root)))
        self.enterContext(patch.object(connectors, "_write_tool_log"))

    def seed_pending(self, *, with_new_table=False):
        with closing(sqlite3.connect(store.db_path("core"))) as db, db:
            db.executescript(LEGACY_SCHEMA)
            self.seed_row(db, "app_pending", "old-id", "pending", "goal")
            if with_new_table:
                db.executescript(connectors.PENDING_SCHEMA)
                self.seed_row(db, "app_pending", "duplicate-id", "pending", "chat")
                self.seed_row(db, "connector_pending", "duplicate-id", "confirmed", "chat")
                self.seed_row(db, "connector_pending", "new-id", "pending", "chat")

    @staticmethod
    def seed_row(db, table, pending_id, state, origin):
        db.execute(
            f"insert into {table} values (?, 'gmail', 'send', '{{}}', 'Send a message', "
            "100, 200, ?, null, null, 110, null, ?)",
            (pending_id, state, origin),
        )

    def assert_migrated(self, expected_ids):
        self.assertEqual([row["id"] for row in connectors.list_pending(now=120)], expected_ids)
        self.assertEqual([row["id"] for row in connectors.list_pending(now=120)], expected_ids)
        with closing(sqlite3.connect(store.db_path("core"))) as db:
            self.assertIsNone(db.execute(
                "select name from sqlite_master where type = 'table' and name = 'app_pending'"
            ).fetchone())
            self.assertEqual(db.execute(
                "select connector, reported_at, origin from connector_pending where id = 'old-id'"
            ).fetchone(), ("gmail", 110, "goal"))
        status, reply = connectors.decide_pending("old-id", "decline", door="app_button", now=120)
        self.assertEqual((status, reply["state"]), (200, "declined"))

    def test_renames_legacy_pending_on_first_read(self):
        self.seed_pending()
        self.assert_migrated(["old-id"])
        with closing(sqlite3.connect(store.db_path("core"))) as db:
            self.assertIsNone(db.execute(
                "select name from sqlite_master where name = 'app_pending_unmerged'").fetchone())

    def test_merges_both_tables_without_reopening_decided_ids(self):
        self.seed_pending(with_new_table=True)
        self.assert_migrated(["new-id", "old-id"])
        with closing(sqlite3.connect(store.db_path("core"))) as db:
            self.assertEqual(db.execute(
                "select state from connector_pending where id = 'duplicate-id'"
            ).fetchone(), ("confirmed",))
            # The colliding legacy row is kept (never discarded) in app_pending_unmerged.
            self.assertEqual(db.execute(
                "select state from app_pending_unmerged where id = 'duplicate-id'"
            ).fetchone(), ("pending",))

    def test_uses_one_folder_for_all_files_of_a_connector(self):
        legacy = self.root / "apps" / "gmail"
        current = self.root / "connectors" / "gmail"
        legacy.mkdir(parents=True)
        (legacy / "rules.db").touch()
        current.parent.mkdir()
        self.assertEqual(compat.resolve_data_file(str(self.root), "gmail", "rules.db"),
                         str(legacy / "rules.db"))
        current.mkdir()
        self.assertEqual(compat.resolve_data_file(str(self.root), "gmail", "rules.db"),
                         str(current / "rules.db"))
        self.assertFalse((current / "rules.db").exists())

    def test_connector_metadata_wins_when_both_keys_are_present(self):
        meta = {"connector": "gmail", "plugin": "maps"}
        self.assertEqual(compat.read_owner_field(meta), (True, "gmail", None))
        self.assertEqual(compat.check_owner_schema_keys(set(meta), frozenset({"connector"})), ([], []))
        self.assertEqual(compat.read_owner_field({"connector": None, "plugin": "maps"}), (True, None, None))
        self.assertEqual(compat.read_owner_field({"plugin": "maps"}), (True, "maps", None))

    def test_empty_connector_dir_env_uses_default_instead_of_legacy_override(self):
        with patch.dict(os.environ, {"RIVIA_CONNECTORS_DIR": "", "RIVIA_APPS_DIR": "~/old-apps"}):
            self.assertEqual(connectors.connectors_dir(), os.path.join(rivia_paths.CODE_ROOT, "connectors"))
            del os.environ["RIVIA_CONNECTORS_DIR"]
            self.assertEqual(connectors.connectors_dir(), os.path.expanduser("~/old-apps"))


if __name__ == "__main__":
    unittest.main()
