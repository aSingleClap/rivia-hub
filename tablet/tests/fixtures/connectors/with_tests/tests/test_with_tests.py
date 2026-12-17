"""Fixture connector test importing the test harness (_paths and rivia_connectors)."""
import os
import sys
import tempfile

_TMP = tempfile.TemporaryDirectory(prefix="rivia_with_tests_")
_RIVIA_DIR = os.path.join(_TMP.name, "rivia")
_DOT_DIR = os.path.join(_TMP.name, "dot")
os.makedirs(_RIVIA_DIR, exist_ok=True)
os.makedirs(_DOT_DIR, mode=0o700, exist_ok=True)
os.environ.update(
    RIVIA_DIR=_RIVIA_DIR,
    RIVIA_HOME=_RIVIA_DIR,
    RIVIA_DOTDIR=_DOT_DIR,
    RIVIA_DB=os.path.join(_TMP.name, "auth.db"),
    RIVIA_ADMIN_TOKEN_PATH=os.path.join(_DOT_DIR, "admin.token"),
)

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "..")))
import _paths  # noqa: E402
_paths.add_code_to_path()

import rivia_connectors  # noqa: E402


def test_connector_name():
    connector_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    assert rivia_connectors.CONNECTOR_NAME_RE.match(os.path.basename(connector_dir))
