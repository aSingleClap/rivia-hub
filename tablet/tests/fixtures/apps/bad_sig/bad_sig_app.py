"""Test-only fixture app with a **kwargs tool signature."""
import rivia_appkit as kit


def call(**kwargs) -> dict:
    return kit.ok(got=len(kwargs))
