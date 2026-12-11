"""Fixture app test importing the test harness (_paths and rivia_apps)."""
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "..")))
import _paths  # noqa: E402
_paths.add_code_to_path()

import rivia_apps  # noqa: E402


def test_app_name():
    app_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    assert rivia_apps.APP_NAME_RE.match(os.path.basename(app_dir))
