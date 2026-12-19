"""Check the tablet's read-only spoken and written turn delivery notes."""

import os
from contextlib import closing
from datetime import datetime
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

TMP = TemporaryDirectory()
root = Path(TMP.name)
rivia = root / "rivia"
dot = root / "dot"
rivia.mkdir()
dot.mkdir()
os.environ.update(
    HOME=str(root),
    RIVIA_HOME=str(rivia),
    RIVIA_DIR=str(rivia),
    RIVIA_DOTDIR=str(dot),
    RIVIA_DB=str(root / "auth.db"),
    RIVIA_ADMIN_TOKEN_PATH=str(dot / "admin.token"),
)
os.environ.pop("RIVIA_CONNECTORS_DIR", None)
os.environ.pop("RIVIA_APPS_DIR", None)

import _paths

_paths.add_code_to_path()

import rivia_emotion_app as emotion_app
import rivia_inject as inject
import rivia_normal as normal
import rivia_speak as speak
import rivia_style as style
import rivia_toggles as toggles
from rivia_delivery import delivery
from rivia_time import TZ

SOFT = "[softly] [soothingly] [calmly] [reassuringly] [gently] [warmly]"
DRY = "[dryly] [deadpan] [wryly] [sighs] [flatly]"
STYLE_CASES = {
    "playful": ("light and quick", "[playfully] [chuckles] [laughs] [teasing] [cheerfully]"),
    "dry": ("dry and unhurried", DRY),
    "deadpan": ("dry and unhurried", DRY),
    "crisp": ("crisp and even", "[matter-of-fact] [briskly] [focused] [confidently]"),
    "gentle": ("gentle and warm", SOFT),
}
MOOD_CASES = {
    **dict.fromkeys(("joy", "surprise", "relief"), ("bright and lively", "[excited] [happily] [delighted] [laughs] [amazed]")),
    **dict.fromkeys(("calm", "contentment"), ("warm and easy", "[warmly] [contentedly] [softly] [hums]")),
    "focused": ("steady and focused", "[focused] [thoughtful] [matter-of-fact]"),
    "neutral": ("curious and warm", "[curious] [thoughtful] [warmly] [chuckles]"),
    **dict.fromkeys(("anger", "annoyance"), ("a little dry", "[dryly] [flatly] [exhales] [tersely]")),
    **dict.fromkeys(("sadness", "distressed", "worried"), ("soft and low", "[softly] [tenderly] [sighs] [gently]")),
}
NEVER = "shout yell scream whisper cry sob weep fear scared afraid terrified panic accent".split()
RULE = (
    "Put a tag at the start of almost every sentence and change it when the feeling changes; use reactions like "
    "[laughs] or [sighs] only when they're real; pace with dashes and ellipses."
)

for name, style_name, quiet, stressed, worked_up in product(
    MOOD_CASES, (*STYLE_CASES, "plain", None), (False, True), (False, True), (False, True)
):
    row = {"style": style_name, "strength": 2, "phase": "steady", "warmth": False,
           "him": {"stressed": stressed, "worked_up": worked_up}}
    voice_text = delivery(row, {"name": name, "intensity": "mild"}, quiet)
    if quiet or stressed or worked_up:
        feel, tags = "soft, slower and reassuring", SOFT
    else:
        feel, tags = STYLE_CASES.get(style_name, MOOD_CASES[name])
    voice, text = voice_text["voice"], voice_text["text"]
    case = (name, style_name, quiet, stressed, worked_up)
    assert voice == f"Spoken delivery: be very expressive. {feel.capitalize()}. Tags that fit now: {tags}. {RULE}", case
    assert text.startswith(f"Written delivery: no square brackets. Show it in the words: {feel};"), case
    assert ("an exclamation when you're genuinely excited" in text) == (name in ("joy", "surprise", "relief")), case
    assert len(voice) <= 400 and len(text) <= 300, case
    assert "[" not in text and "*" not in voice, case
    assert all(word not in (voice + text).lower() for word in NEVER), case

assert "Tags that fit now: " + MOOD_CASES["neutral"][1] in delivery(None, None, False)["voice"]
assert "light and quick" in delivery({"style": "playful", "him": {"text": "unique message"}}, None, False)["text"]
assert all("unique message" not in note for note in
           delivery({"style": "playful", "him": {"text": "unique message"}}, None, False).values())


def at(hour, minute=0):
    return datetime(2026, 12, 18, hour, minute, tzinfo=TZ).timestamp()


with patch.object(speak, "get_settings", return_value={"quiet_start": "22:00", "quiet_end": "06:00"}):
    assert emotion_app._delivery_quiet_now(at(22))
    assert emotion_app._delivery_quiet_now(at(5, 59))
    assert not emotion_app._delivery_quiet_now(at(6))
    assert not emotion_app._delivery_quiet_now(at(21, 59))
with patch.object(speak, "get_settings", return_value={"quiet_start": "12:00", "quiet_end": "14:00"}):
    assert emotion_app._delivery_quiet_now(at(12))
    assert not emotion_app._delivery_quiet_now(at(14))
with patch.object(speak, "get_settings", return_value={"quiet_start": "12:00", "quiet_end": "12:00"}):
    assert not emotion_app._delivery_quiet_now(at(12))

now = at(12)
assert emotion_app._delivery_style_row(now) is None
style_row = {"style": "playful", "strength": 2}
with closing(normal.db_open()) as con:
    style.prepare(con)
    style._log(con, "line", now - style.LINE_FRESH_S, style_row)
    style._log(con, "reaction", now, {"style": "dry"})
assert emotion_app._delivery_style_row(now) == style_row
assert emotion_app._delivery_style_row(now + 1) is None

empty = {"voice": "", "text": ""}
snapshot = {"line": "mood: joy, intensity 2 of 4", "name": "joy", "intensity": "mild"}
with (
    patch.object(inject, "SHADOW", False),
    patch.object(inject, "layer_on", return_value=True),
    patch.object(inject, "_build", return_value=({}, snapshot)) as build,
    patch.object(inject, "_log") as log,
    patch.object(emotion_app, "_delivery_quiet_now", return_value=False),
    patch.object(emotion_app, "_delivery_style_row", return_value=None),
):
    toggles.set_switch("l8.line", False, door="app_button")
    assert emotion_app.line_reply()["delivery"] == empty
    toggles.set_switch("l8.line", True, door="app_button")
    build.reset_mock()
    log.reset_mock()
    out = emotion_app.line_reply()
    assert out["line"] == snapshot["line"]
    assert out["delivery"] == delivery(None, {"name": "joy", "intensity": "mild"}, False)
    build.assert_called_once_with()
    log.assert_called_once_with(snapshot, {}, False, out["line"])
    with patch.object(emotion_app, "_delivery_quiet_now", side_effect=ValueError):
        out = emotion_app.line_reply()
        assert out["delivery"] == empty and out["line"] == snapshot["line"]
    with patch.object(inject, "_build", side_effect=RuntimeError):
        assert emotion_app.line_reply()["delivery"] == empty

print("PASS: spoken and written delivery palettes and turn context")
