"""The ONE place the tests learn where Rivia's code is.

Every test starts with:

    import _paths  # tests/_paths.py: where the code is
    _paths.add_code_to_path()

That import works from any working directory, because Python puts a script's own
folder (tablet/tests/) at the front of sys.path when it runs it.

When the server modules move into folders (reorganize, step 2), only this file
changes: add_code_to_path(), src() and code_files() learn the new folders, and
the tests keep asking for code files by name.

CODE, REPO and FIXTURES are pathlib.Path objects. src(), rivia_sh() and
code_files() return plain str paths, ready for open(), ast.parse() and
subprocess.
"""
import os
import sys
from pathlib import Path

TESTS = Path(os.path.dirname(os.path.abspath(__file__)))  # this folder: tablet/tests
CODE = TESTS.parent          # the code folder (tablet/, or the live install folder)
REPO = CODE.parent           # the repo root (public/ lives here)
FIXTURES = TESTS / "fixtures"

# The folders the server modules live in. Step 1: just CODE.
_CODE_DIRS = [CODE]

MIN_CODE_FILES = 50          # code_files() must find at least this many, or it raises


def add_code_to_path():
    """Put the code folder(s) at the front of sys.path (once each)."""
    for d in reversed(_CODE_DIRS):
        d = str(d)
        while d in sys.path:
            sys.path.remove(d)
        sys.path.insert(0, d)


def src(name):
    """The path (str) of a code file by its file name, e.g. src("rivia_server.py").

    Raises FileNotFoundError if no code folder has it: it never returns a path
    that doesn't exist.
    """
    if os.path.basename(name) != name:
        raise ValueError("src() takes a bare file name, not a path: %r" % (name,))
    for d in _CODE_DIRS:
        p = d / name
        if p.is_file():
            return str(p)
    raise FileNotFoundError("no code file named %r in %s" % (name, ", ".join(str(d) for d in _CODE_DIRS)))


def code_files():
    """Sorted absolute paths (str) of every non-test .py file of the server code.

    Raises RuntimeError if it finds fewer than MIN_CODE_FILES, so a scan over it
    can never pass just because it found nothing.
    """
    found = []
    for d in _CODE_DIRS:
        for f in os.listdir(d):
            if f.endswith(".py") and not f.startswith("test_") and (d / f).is_file():
                found.append(str(d / f))
    found.sort()
    if len(found) < MIN_CODE_FILES:
        raise RuntimeError("code_files() found only %d .py files in %s (expected >= %d)"
                           % (len(found), ", ".join(str(d) for d in _CODE_DIRS), MIN_CODE_FILES))
    return found


def rivia_sh():
    """The path (str) of rivia.sh."""
    return src("rivia.sh")
