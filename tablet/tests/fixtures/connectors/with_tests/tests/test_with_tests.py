"""Fixture connector test importing the test harness (_paths and rivia_connectors)."""
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "..")))
import _paths  # noqa: E402
_paths.add_code_to_path()

import rivia_connectors  # noqa: E402


def test_connector_name():
    connector_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    assert rivia_connectors.CONNECTOR_NAME_RE.match(os.path.basename(connector_dir))
