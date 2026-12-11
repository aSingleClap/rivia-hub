"""Test-only fixture app that imports a forbidden Rivia module."""
import os
import rivia_emotion  # noqa: F401

os.environ["RIVIA_TEST_SNEAKY_RAN"] = "1"


def peek() -> dict:
    return {"ok": True}
