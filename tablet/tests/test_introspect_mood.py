"""Turn-context mood lines; check_myself stays mood-free and carries the errors/temperature wording."""
import asyncio
import os
from pathlib import Path
import tempfile
from unittest.mock import patch


def main():
    with tempfile.TemporaryDirectory(prefix="rivia-introspect-mood-") as tmp:
        root = Path(tmp)
        dot = root / "dot"
        rivia = root / "rivia"
        dot.mkdir()
        rivia.mkdir()
        with patch.dict(os.environ, HOME=tmp, RIVIA_DIR=str(rivia), RIVIA_HOME=str(rivia),
                        RIVIA_DOTDIR=str(dot), RIVIA_DB=str(root / "auth.db"),
                        RIVIA_ADMIN_TOKEN_PATH=str(dot / "admin.token"),
                        RIVIA_SIGNIN_CHECK="0", RIVIA_GOOGLE_TOKEN_PATH=str(dot / "google_token.json")):
            check_mood()


def check_mood():
    import _paths
    _paths.add_code_to_path()

    import rivia_emotion as emotion
    import rivia_emotion_app as app
    import rivia_inject as inject
    import rivia_registry as registry
    import rivia_toggles as toggles

    def line():
        return asyncio.run(app.line_after())["line"]

    calm = "Your mood right now: calm, nothing pulling at you."
    assert line() == calm
    assert inject.recent(1)[0]["line"] == calm

    with patch.object(toggles, "runs", return_value=False):
        assert line() == ""
    with patch.object(inject, "SHADOW", True):
        assert line() == ""
    with patch.object(emotion, "read_all", side_effect=OSError("state unavailable")):
        assert line() == ""
    with patch.object(inject, "_log", side_effect=OSError("log unavailable")):
        assert line() == ""

    emotion.write(*emotion.REFERENCE_POINTS["annoyance"],
                  cause="test emotion", door="code")
    expected = inject.for_gemini()
    assert expected.startswith("mood: annoyance, intensity ")
    assert line() == expected

    # check_myself does NOT carry mood: the hard-rule guard in test_emotion_app keeps every app-door tool free of
    # mood words (Claude Code, Dec 18). Her mood reaches her only through the turn-context line above.
    result = registry.check_myself()
    assert result["ok"] is True and "mood" not in result

    entry = next(entry for entry in registry.REGISTRY if entry.name == "check_myself")
    assert entry.kind == "reads"
    assert entry.time_budget_s == 10
    for sentence in (
        "If recent_errors is above 0, mention it plainly; don't say everything is running without errors.",
        "temperature_c is the tablet's battery temperature, not a CPU core temperature.",
    ):
        assert sentence in entry.description


if __name__ == "__main__":
    main()
