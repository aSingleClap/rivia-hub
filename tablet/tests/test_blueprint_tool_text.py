"""request_blueprint's description tells Rivia when to add a plugin piece and the exact piece fields (Jordan, Dec 17)."""
import os
import tempfile

# Temp paths for the whole run, set before any rivia import (WORKER-RULES test isolation).
TMP = tempfile.mkdtemp(prefix="rivia-bp-text-")
for _name in ("RIVIA_CONNECTORS_DIR", "RIVIA_APPS_DIR"):
    os.environ.pop(_name, None)
os.environ.update(
    HOME=TMP,
    RIVIA_DIR=os.path.join(TMP, "rivia"),
    RIVIA_DOTDIR=os.path.join(TMP, "dot"),
    RIVIA_DB=os.path.join(TMP, "auth.db"),
    RIVIA_ADMIN_TOKEN_PATH=os.path.join(TMP, "dot", "admin.token"),
)

import _paths  # noqa: E402
_paths.add_code_to_path()

import rivia_builder as builder  # noqa: E402
import rivia_registry as reg  # noqa: E402

desc = reg.entry_by_name("request_blueprint").description
for needle in (
    "one feature Jordan would switch on as a whole",
    "also add one plugin piece naming that bundle",
    "{type, name, status, what}",
    "status is existing or to_build",
    "<connector>.<tool>",
    "Use the smallest type that does the job",  # Jordan's Dec 16 wording is kept
    "that is a new tool piece, not a plugin",
):
    assert needle in desc, "missing %r" % needle
# The words match the builder: the same piece keys, types and statuses.
assert set(builder.PIECE_KEYS) == {"type", "name", "status", "what"}, builder.PIECE_KEYS
assert set(builder.PIECE_TYPES) == {"tool", "skill", "routine", "plugin"}, builder.PIECE_TYPES
assert set(builder.PIECE_STATUSES) == {"existing", "to_build"}, builder.PIECE_STATUSES
print("BLUEPRINT TOOL TEXT PASS")
