"""Test-only fixture app that ships its own tests/ folder."""
import rivia_appkit as kit


def echo(word: str = "ok") -> dict:
    return kit.ok(word=word)
