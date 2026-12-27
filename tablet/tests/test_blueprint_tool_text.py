"""The blueprint description covers standalone pieces and sends plugin building to drafts."""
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
    "A plugin starts as a draft.",
    "Start it with change_plugin_draft",
    "He submits under Connectors, Plugins.",
    "{type, name, status, what}",
    "status is existing or to_build",
    "<connector>.<tool>",
    "starts with a lowercase letter and is 3 to 41",
    "Use the smallest type that does the job",  # Jordan's Dec 16 wording is kept
    "A new service, sign-in or data store needs a tool piece.",
    "'other:<short text>'",
    "no colons",
    "only for an ability you lack entirely",
    "pass withdraw",
):
    assert needle in desc, "missing %r" % needle
# The words match the builder: the same piece keys, types and statuses.
assert set(builder.PIECE_KEYS) == {"type", "name", "status", "what"}, builder.PIECE_KEYS
assert set(builder.PIECE_TYPES) == {"tool", "skill", "routine", "plugin"}, builder.PIECE_TYPES
assert set(builder.PIECE_STATUSES) == {"existing", "to_build"}, builder.PIECE_STATUSES
# The dotted existing-tool form the description offers is really accepted by the front door (validate_request),
# and a plain name breaking the stated rule is refused (Codex review).
_body, _errs = builder.validate_request(
    "Read my calendar", [{"type": "tool", "name": "calendar.calendar_list_events", "status": "existing", "what": "Read events"}])
assert not _errs and _body is not None, _errs
_body, _errs = builder.validate_request("x", [{"type": "skill", "name": "9bad", "status": "to_build", "what": "x"}])
assert _errs and any("name must" in e for e in _errs), _errs
_body, _errs = builder.validate_request("x", [{"type": "skill", "name": "ab", "status": "to_build", "what": "x"}])
assert _errs and any("name must" in e for e in _errs), _errs
# The reads/changes and depends formats the description gives are what the builder accepts (decision 46 wording).
_body, _errs = builder.validate_request(
    "Read my calendar", [{"type": "skill", "name": "plan_my_day", "status": "to_build", "what": "x"}],
    reads=["calendar.calendar_list_events", "other:weather forecast"], depends=["calendar", "maps"])
assert not _errs and _body is not None, _errs
_body, _errs = builder.validate_request(
    "x", [{"type": "skill", "name": "plan_my_day", "status": "to_build", "what": "x"}], depends=["other:weather"])
assert _errs and any("depends" in e for e in _errs), _errs
_body, _errs = builder.validate_request(
    "x", [{"type": "skill", "name": "plan_my_day", "status": "to_build", "what": "x"}], reads=["calendar"])
assert _errs and any("reads" in e for e in _errs), _errs
for kind in ("routine", "skill", "plugin"):
    reply = reg.request_blueprint("Talk through the coming week on Sundays", [
        {"type": kind, "name": "week_review", "status": "to_build", "what": "Review the week together"},
    ], his_answers="Sundays at 7 PM")
    assert reply["code"] == "plugin_draft" and "change_plugin_draft" in reply["say"], reply
assert builder.my_blueprints() == []
print("BLUEPRINT TOOL TEXT PASS")
