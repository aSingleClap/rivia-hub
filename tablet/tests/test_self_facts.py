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
import rivia_toggles as toggles  # noqa: E402


def facts_in_memory():
    view = memory_app.context_view(record=False)
    assert view["on"]
    facts = view["text"].split("\n\n", 1)[0]
    assert facts == memory_app.self_facts()
    assert facts.endswith(".")
    # The complete original self-facts (head + live tool clause + tail) are the exact prefix, in both switch states.
    original = memory_app._SELF_FACTS_HEAD + registry.self_facts_tools_clause() + memory_app._SELF_FACTS_TAIL
    assert facts.startswith(original), "original self-facts must be kept whole and word for word"
    # The original always-true facts are kept whole (SELF_CHARS is the dream's 'self'-memory budget, not this text).
    assert "Each night your dream (a stronger Gemini model)" in facts
    assert "You can't see your own code" in facts
    assert "When the tablet offers you tools in a reply, you can use them: " + registry.self_facts_tools_clause() in facts
    assert ("You can't connect a new service or account (for example a bank) yourself, but you can file a blueprint "
            "for Jordan to decide.") in facts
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
assert "Your quiet hours are {quiet_start}-{quiet_end} New York time".format(**defaults) in facts
assert "You only speak when Jordan messages you." not in facts

speak.update_settings({"quiet_start": "21:45", "quiet_end": "07:15"})
changed = facts_in_memory()
assert "Your quiet hours are 21:45-07:15 New York time" in changed, "live quiet hours, no re-import needed"
assert "Your quiet hours are {quiet_start}-{quiet_end} New York time".format(**defaults) not in changed

toggles.set_switch("speak.on_own", False, door="app_button")
off = facts_in_memory()
assert "You only speak when Jordan messages you." in off
assert "You can bring things up yourself" not in off
assert "quiet hours" not in off

print("self facts follow live speaking settings and keep every original fact")
