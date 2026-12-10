"""The ONE place the tests learn where Rivia's code is.

Every test starts with:

    import _paths  # tests/_paths.py: where the code is
    _paths.add_code_to_path()

That import works from any working directory, because Python puts a script's own
folder (tablet/tests/) at the front of sys.path when it runs it.

When the server modules moved into folders (reorganize, step 2), only this file
changed: add_code_to_path() calls rivia_paths.add() (the server's own one place),
src() and code_files() look in the code folder and core/ doors/ body/ mind/ memory/,
and the tests keep asking for code files by name.

add_code_to_path() also puts the same folders at the front of $PYTHONPATH, the way
rivia.sh does, so a test that runs a module as a script in a subprocess (e.g.
`python <src("rivia_auth.py")> mint-token`) finds the other modules by name too.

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

# The folders the server modules live in (step 2): the code folder's top, then the five module folders.
FOLDERS = ("core", "doors", "body", "mind", "memory")
_CODE_DIRS = [CODE] + [CODE / f for f in FOLDERS]

MIN_CODE_FILES = 50          # code_files() must find at least this many, or it raises


def code_dirs():
    """The code folder and the five module folders, as str paths (the order they go on sys.path)."""
    return [str(d) for d in _CODE_DIRS]


def pythonpath():
    """A PYTHONPATH value (str) for a subprocess that must find every module by name."""
    return os.pathsep.join(code_dirs())


def add_code_to_path():
    """Put the code folder(s) at the front of sys.path (once each) through rivia_paths.add(), and at the
    front of $PYTHONPATH for subprocesses."""
    d = str(CODE)
    while d in sys.path:
        sys.path.remove(d)
    sys.path.insert(0, d)
    import rivia_paths
    if os.path.abspath(rivia_paths.CODE_ROOT) != os.path.abspath(d):
        raise RuntimeError("rivia_paths came from %s, not this code folder %s" % (rivia_paths.__file__, d))
    rivia_paths.add()
    mine = code_dirs()
    rest = [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p and p not in mine]
    os.environ["PYTHONPATH"] = os.pathsep.join(mine + rest)


def src(name):
    """The path (str) of a code file by its file name, e.g. src("rivia_server.py").

    Looks in the code folder and the five module folders. Raises FileNotFoundError if none has it and
    RuntimeError if more than one does: it never returns a path that doesn't exist or a guess.
    """
    if os.path.basename(name) != name:
        raise ValueError("src() takes a bare file name, not a path: %r" % (name,))
    hits = [d / name for d in _CODE_DIRS if (d / name).is_file()]
    if len(hits) > 1:
        raise RuntimeError("more than one code file named %r: %s" % (name, ", ".join(str(p) for p in hits)))
    if hits:
        return str(hits[0])
    raise FileNotFoundError("no code file named %r in %s" % (name, ", ".join(str(d) for d in _CODE_DIRS)))


def code_files():
    """Sorted absolute paths (str) of every non-test .py file of the server code.

    Raises RuntimeError if it finds fewer than MIN_CODE_FILES, so a scan over it
    can never pass just because it found nothing.
    """
    found = []
    for d in _CODE_DIRS:
        if not d.is_dir():
            raise RuntimeError("code_files(): missing code folder %s" % d)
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
