"""Simple check that 2 + 2 is 4.

Runs under pytest, or directly: python3 tablet/tests/test_readme_title.py
"""


def test_math():
    assert 2 + 2 == 4


if __name__ == "__main__":
    test_math()
    print("PASS")
