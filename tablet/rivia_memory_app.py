# rivia_memory_app.py: the phone app's door for the memory suite (Memory spec M2, Jordan Dec 3: "Yes").
#
#   GET /app/memory   the Memory Suite screen's data: whether the Day Log is logging, the newest dream report (M3),
#                     and counts only (today's log,
#                     long-term memories, open questions, archived nights). Never any message text.
#
# Same pattern as /app/toggles: a plain route behind the app token, never an MCP tool, so Gemini can't see or call
# it. The day log itself is filled by the words copy (/app/trust/words) and the reply copy (/app/appraisal/reply);
# The Day Log's switch (id l9) is set through /app/toggles like every other switch.
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

PATH = "/app/memory"
ALL_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]

# What is built so far, in the spec's order. The app shows these as they are.
STEPS = (
    ("M1", "Day log", "built", "Your typed messages and her replies, kept one day in today.db, never sent to Drive."),
    ("M2", "Chats and her replies", "built", "Her finished replies and which chat each message was in."),
    ("M3", "Dream, shadow", "built", "Each night at 03:30 a stronger model writes a dream report. Saves nothing yet."),
    ("M4", "Dream, live", "next", "The dream saves long-term memories, archives the day (3 nights) and clears it."),
    ("M5", "Recall", "later", "What she knows about you goes into her replies, plus one question in casual chat."),
    ("M6", "Memory screen", "later", "See, edit and delete what she remembers; read the dream reports."),
)


def _err(status, code, msg):
    return JSONResponse({"ok": False, "code": code, "error": msg}, status_code=status)


def view():
    import rivia_memory as memory
    import rivia_toggles as toggles
    out = {"ok": True, "on": toggles.runs("l9"), "keeps": {"raw_days": 1, "archive_nights": 3},
           "dream_at": "03:30", "steps": [{"id": i, "title": t, "state": st, "what": w} for i, t, st, w in STEPS]}
    try:
        out["counts"] = memory.counts()
    except Exception as e:  # noqa: BLE001
        out["counts"] = None
        out["problem"] = "couldn't count the memory databases (%s)" % type(e).__name__
    # M3: the newest dream report (her model's plain lines and counts; checked to copy none of his words).
    try:
        import rivia_dream as dream
        out["dream_on"] = toggles.runs("l9.dream")
        out["last_dream"] = dream.last_report()
    except Exception as e:  # noqa: BLE001
        out["dream_on"], out["last_dream"] = False, None
        out["problem"] = "couldn't read the dream reports (%s)" % type(e).__name__
    return out


async def card(request: Request):
    if request.method not in ("GET", "HEAD"):
        return _err(405, "method_not_allowed", "use GET")
    try:
        return JSONResponse(view())
    except Exception as e:  # noqa: BLE001  (a broken file must not take the server down)
        return _err(500, "internal", type(e).__name__)


def routes():
    """What rivia_server hands build_app. Every method lands here (405 for the rest) so none falls through to the
    /app MCP mount."""
    return [Route(PATH, card, methods=ALL_METHODS)]
