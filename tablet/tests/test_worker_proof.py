"""Worker proof test: checks that 1 + 1 == 2 and prints PASS.

A tiny standalone check that the agent job worker can add a test and run it.
It needs no setup, touches no Rivia files and makes no network calls.

Run: python test_worker_proof.py
"""
import sys


def test_one_plus_one():
    assert 1 + 1 == 2


if __name__ == "__main__":
    if 1 + 1 == 2:
        print("PASS")
        sys.exit(0)
    print("FAIL")
    sys.exit(1)
