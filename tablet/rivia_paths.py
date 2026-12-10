"""rivia_paths.py: the ONE place the server learns where its code is (reorganize, step 2).

The server modules live in five folders by job (core/, doors/, body/, mind/, memory/), but they keep
their names and import each other the same way as before (`import rivia_tools as tools`), because
add() puts the code folder and each module folder on sys.path. rivia_server.py calls add() before it
imports anything else; rivia.sh puts the same folders on PYTHONPATH for every `python <folder>/rivia_x.py`.

CODE_ROOT is the code folder's top (tablet/ in the repo, ~/storage/shared/rivia when installed):
INSTALLED_COMMIT and rivia_server.py live there. This file imports nothing but os and sys.
"""
import os
import sys

CODE_ROOT = os.path.dirname(os.path.abspath(__file__))
FOLDERS = ("core", "doors", "body", "mind", "memory")


def dirs():
    """CODE_ROOT, then each module folder, as absolute str paths (the order they go on sys.path)."""
    return [CODE_ROOT] + [os.path.join(CODE_ROOT, f) for f in FOLDERS]


def add():
    """Put CODE_ROOT and the five folders at the front of sys.path, once each (safe to call again)."""
    want = dirs()
    sys.path[:] = want + [p for p in sys.path if p not in want]
    return want
