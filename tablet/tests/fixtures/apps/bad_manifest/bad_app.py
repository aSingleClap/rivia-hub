"""Test-only fixture app paired with an invalid manifest."""
import rivia_appkit as kit


def peek() -> dict:
    return kit.ok(peeked=True)
