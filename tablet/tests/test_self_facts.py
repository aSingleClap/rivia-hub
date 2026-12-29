"""Self-description in the memory block follows live settings."""
import os
import tempfile
from unittest.mock import patch

tmp = tempfile.TemporaryDirectory()
os.environ.update(
    HOME=tmp.name,
    RIVIA_HOME=tmp.name,
    RIVIA_DIR=tmp.name,
    RIVIA_DOTDIR=tmp.name,
    RIVIA_DB=os.path.join(tmp.name, "auth.db"),
    RIVIA_ADMIN_TOKEN_PATH=os.path.join(tmp.name, "admin.token"),
    RIVIA_MEMORY_LOG="1",
)

import _paths  # noqa: E402
_paths.add_code_to_path()

import rivia_memory_app as memory_app  # noqa: E402
import rivia_registry as registry  # noqa: E402
import rivia_speak as speak  # noqa: E402
import rivia_time as rtime  # noqa: E402
import rivia_toggles as toggles  # noqa: E402


def facts_in_memory():
    view = memory_app.context_view(record=False)
    assert view["on"]
    facts = view["text"].split("\n\n", 1)[0]
    assert facts == memory_app.self_facts()
    assert facts.endswith(".")
    # The complete original self-facts (head + live tool clause + tail) are the exact prefix, in both switch states.
    # T122: the dream sentence is part of that original only while the dream switch (l9.dream) runs.
    dream_sentence = memory_app._DREAM_SENTENCE if toggles.runs("l9.dream") else memory_app._DREAM_OFF_SENTENCE
    original = (memory_app._SELF_FACTS_HEAD_A + dream_sentence + memory_app._SELF_FACTS_HEAD_B
                + registry.self_facts_tools_clause() + memory_app._SELF_FACTS_TAIL)
    assert facts.startswith(original), "original self-facts must be kept whole and word for word"
    if toggles.runs("l9.dream"):
        assert facts.startswith(memory_app._SELF_FACTS_HEAD + registry.self_facts_tools_clause()
                                + memory_app._SELF_FACTS_TAIL)
        assert "Each night your dream (a stronger Gemini model)" in facts
    else:
        assert "Your nightly dream is switched off right now, so today's chats are not being sorted into memories." in facts
        assert "Each night your dream" not in facts
    # T122 B3: her moods and my_tools, always.
    assert ("You have moods: the tablet works out how you feel from what happens and adds it before each reply; "
            "when nothing is pulling at you, you're calm.") in facts
    assert ("When Jordan asks what you can do or which tools you have, call my_tools instead of answering from "
            "memory.") in facts
    assert "You can't see your own code" in facts
    assert "When the tablet offers you tools in a reply, you can use them: " + registry.self_facts_tools_clause() in facts
    assert "Start a draft with change_plugin_draft as soon as he asks for recurring or related tasks." in facts
    assert "Use request_blueprint only for missing abilities." in facts
    assert "Claim changes only when a tool made them." in facts
    assert "talk about it as your own doing" in facts
    assert "don't bring up what's behind it, such as agents, unless Jordan asks about it, and then answer truthfully" in facts
    return facts


toggles.set_switch("l9", True, door="app_button")
toggles.set_switch("speak.on_own", True, door="app_button")
defaults = speak.get_settings()
facts = facts_in_memory()
assert "You can bring things up yourself: topics you want to raise wait in your talk queue" in facts
assert '"Rivia wants to talk" notification' in facts
assert "with his headphones in and nothing blocking you may say them" in facts
assert "a topic he ignores waits until he asks" in facts
default_quiet = "%s-%s" % (rtime.clock12(defaults["quiet_start"]), rtime.clock12(defaults["quiet_end"]))
assert ("Your quiet hours are %s New York time" % default_quiet) in facts
assert "You only speak when Jordan messages you." not in facts

speak.update_settings({"quiet_start": "21:45", "quiet_end": "07:15"})
changed = facts_in_memory()
assert "Your quiet hours are 9:45 PM-7:15 AM New York time" in changed, "live quiet hours, no re-import needed"
assert ("Your quiet hours are %s New York time" % default_quiet) not in changed

toggles.set_switch("speak.on_own", False, door="app_button")
off = facts_in_memory()
assert "You only speak when Jordan messages you." in off
assert "You can bring things up yourself" not in off
assert "quiet hours" not in off

toggles.set_switch("l9.dream", False, door="app_button")
facts_in_memory()
toggles.set_switch("l9.dream", True, door="app_button")

print("self facts follow live speaking settings and keep every original fact")


# Dec 20 (T143 talk test): the live ladder level and the no-invented-screens rule are in her self-facts; the how-to
# steps and real app screens are in the blueprint and trigger tool descriptions.
import rivia_registry as _reg  # noqa: E402
_facts = memory_app.self_facts()
assert "Trigger ladder: level 1 (you file triggers he asks for and they wait for his yes)." in _facts
_desc = {e.name: e.description for e in _reg.REGISTRY}
assert "Activity, Approvals, Plans" in _desc["request_blueprint"]
assert "Nothing is built or turned on by filing." in _desc["request_blueprint"]
assert "He submits under Connectors, Plugins." in _desc["request_blueprint"]
assert "never invent a screen or switch" in _desc["request_blueprint"]
assert "Settings, Speaking up, Triggers, Add trigger" in _desc["my_triggers"]
print("how-to facts ok")

def test_self_facts_switched_off_clause():
    # T247: the switched-off list is its own line (registry.switched_off_clause), never inside her self-description,
    # which must stay under 3500 units.
    clause = registry.self_facts_tools_clause()
    assert "Off right now" not in clause and "Switched off right now" not in clause, \
        f"self-description must not carry the switched-off list: {clause}"
    off = registry.switched_off_clause()
    # With no connectors or switches registered in a clean test env, switched-off features are named
    assert off.startswith("Off right now: "), f"expected switched-off list: {off}"
    assert "deep research" in off, f"expected deep research in switched-off list: {off}"
    assert "never pretend" in off, f"expected anti-pretend rule: {off}"
    print("switched-off clause ok")

test_self_facts_switched_off_clause()

# Cache keys change immediately on an external edit or a live gate change.
from types import SimpleNamespace
import json

entry = SimpleNamespace(name="example", kind="reads", summary="before")
with patch.object(registry, "listed_entries", return_value=[entry]) as live:
    assert "before" in registry.self_facts_tools_clause()
    assert "before" in registry.self_facts_tools_clause()
    assert live.call_count == 2 and registry._tools_clause.cache_info().hits >= 1
    entry.summary = "after"
    assert "after" in registry.self_facts_tools_clause()
    live.return_value = []
    assert "example" not in registry.self_facts_tools_clause()

choices, _ = toggles._read_file()
choices["l9.dream"] = False
assert toggles._read_file()[0].get("l9.dream", True)
with open(toggles.path() + ".external", "w") as external:
    json.dump({"version": 1, "choices": {"l9.dream": False}}, external)
os.replace(toggles.path() + ".external", toggles.path())
assert toggles._read_file()[0]["l9.dream"] is False
for i in range(16):
    with open(toggles.path(), "w") as f:
        value = "true " if i % 2 else "false"
        f.write('{"version":1,"choices":{"l9.dream":' + value + '}}')
    assert toggles._read_file()[0]["l9.dream"] == bool(i % 2)
os.unlink(toggles.path())
assert toggles._read_file() == ({}, None)
print("Live tool gates, changed descriptions and external settings invalidation passed")
