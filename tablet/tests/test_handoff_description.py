"""T247 B: hand_off's description tells her to use it when Jordan says "hand off", "in the background" or
"while I do something else", also for a single job.
    python test_handoff_description.py
    python -m pytest test_handoff_description.py
"""
import os
import sys
import tempfile

TMP = tempfile.mkdtemp()
os.environ.update(HOME=TMP, RIVIA_HOME=TMP, RIVIA_DIR=TMP, RIVIA_DOTDIR=TMP, RIVIA_DB=os.path.join(TMP, "auth.db"))
import _paths  # noqa: E402
_paths.add_code_to_path()
import rivia_registry as registry  # noqa: E402

DESC = registry.entry_by_name("hand_off").description


def test_hand_off_description_covers_his_words():
    for phrase in ('"hand off"', '"in the background"', '"while I do something else"'):
        assert phrase in DESC, phrase
    assert "also for a single job" in DESC


def test_hand_off_description_keeps_the_old_guidance():
    assert "two or more things" in DESC
    assert "A single quick question you just answer on the spot." in DESC
    assert registry.entry_by_name("hand_off").kind == "acts"


if __name__ == "__main__":
    fails = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            try:
                fn()
                print("  ok . " + name)
            except AssertionError as e:
                fails += 1
                print("FAIL . %s: %s" % (name, e))
    print("%d failed" % fails)
    sys.exit(1 if fails else 0)
