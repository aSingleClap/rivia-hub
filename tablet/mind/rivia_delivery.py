"""Spoken and written instructions from Layer 8 style and the turn's mood."""

_SOFT = "[softly] [soothingly] [calmly] [reassuringly] [gently] [warmly]"
_DRY = ("dry and unhurried", "[dryly] [deadpan] [wryly] [sighs] [flatly]")
_STYLE_PALETTES = {
    "playful": ("light and quick", "[playfully] [chuckles] [laughs] [teasing] [cheerfully]"),
    "dry": _DRY,
    "deadpan": _DRY,
    "crisp": ("crisp and even", "[matter-of-fact] [briskly] [focused] [confidently]"),
    "gentle": ("gentle and warm", _SOFT),
}

_BRIGHT = ("bright and lively", "[excited] [happily] [delighted] [laughs] [amazed]")
_WARM = ("warm and easy", "[warmly] [contentedly] [softly] [hums]")
_TERSE = ("a little dry", "[dryly] [flatly] [exhales] [tersely]")
_LOW = ("quiet and low", "[softly] [quietly] [sighs] [gently]")
_CURIOUS = ("curious and warm", "[curious] [thoughtful] [warmly] [chuckles]")
_EXCITED_MOODS = ("joy", "surprise", "relief")
_MOOD_PALETTES = {
    **dict.fromkeys(_EXCITED_MOODS, _BRIGHT),
    **dict.fromkeys(("contentment", "calm"), _WARM),
    "focused": ("steady and focused", "[focused] [thoughtful] [matter-of-fact]"),
    "neutral": _CURIOUS,
    **dict.fromkeys(("annoyance", "anger"), _TERSE),
    **dict.fromkeys(("sadness", "distressed", "worried"), _LOW),
}


def delivery(style_row: dict | None, mood: dict | None, quiet_now: bool) -> dict[str, str]:
    """Choose a palette and format both channels using only fixed wording."""
    row = style_row or {}
    him = row.get("him") or {}
    name = (mood or {}).get("name")
    if quiet_now or him.get("stressed") or him.get("worked_up"):
        feel, tags = "soft, slower and reassuring", _SOFT
    else:
        feel, tags = _STYLE_PALETTES.get(row.get("style")) or _MOOD_PALETTES.get(name, _CURIOUS)

    voice = (
        f"Spoken delivery: be very expressive. {feel.capitalize()}. Tags that fit now: {tags}. "
        "Put a tag at the start of almost every sentence and change it when the feeling changes; use reactions like "
        "[laughs] or [sighs] only when they're real; pace with dashes and ellipses."
    )
    exclamation = ", and an exclamation when you're genuinely excited" if name in _EXCITED_MOODS else ""
    text = (
        f"Written delivery: no square brackets. Show it in the words: {feel}; use *italics* for a soft or wry aside, "
        f"**bold** only for real emphasis, an ellipsis for a trailing thought, a dash for a beat{exclamation}."
    )
    return {"voice": voice, "text": text}
