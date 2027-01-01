# rivia_memory_app.py: the phone app's door for the memory suite (Memory spec M2, Jordan Dec 3: "Yes").
#
#   GET  /phone/v1/screens/memory         the Memory Suite screen's data: whether the Day Log is logging, the newest
#                     dream report (M3), and counts only (today's log, long-term memories, open questions, archived
#                     nights). Never any message text.
#   GET  /phone/v1/screens/memory/items   M6: every active memory, open questions, the last 7 dream reports
#   POST /phone/v1/settings/memory/item      M6: {"id", "action": "forget" | "delete" | "edit", "text"?}  Jordan only
#   POST /phone/v1/settings/memory/question  M6: {"id", "action": "drop"}  Jordan only
#   POST /phone/v1/turn/image?message_id=<his id>&chat_id=<id>&at=<ms>   Dec 6: a photo he sent (the JPEG is the body,
#                     at most 4 MB), kept in ~/rivia/images/<day>/ with a line in the day log. Never returns the photo.
#                     T156: with a priv-prefixed query key the photo is never kept or described: 200
#                     {"ok": true, "stored": false, "private": true}.
#   context_view() / context_after()      M5 recall half of GET /phone/v1/turn/context (rivia_turn_app).
#
# Same pattern as /phone/v1/screens/toggles: plain routes behind the app token, never MCP tools, so Gemini can't see or
# call them. The day log itself is filled by the words copy (/phone/v1/turn/words) and the reply copy
# (/phone/v1/turn/reply); the Day Log's switch (id l9) is set through /phone/v1/settings/toggles like every other switch.
import json
import time

import rivia_time as rtime
import rivia_perf as perf

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

SCREEN_PATH = "/phone/v1/screens/memory"
ITEMS_PATH = "/phone/v1/screens/memory/items"
ITEM_PATH = "/phone/v1/settings/memory/item"
QUESTION_PATH = "/phone/v1/settings/memory/question"
IMAGE_PATH = "/phone/v1/turn/image"
ALL_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]

# The six parts in the spec's order, each with the switch it runs under (None: no switch of its own). All are built.
# Dec 5 (Jordan: "Yes do both", on showing whether each part is on): each step also says "on", whether its switch runs
# right now, so the app can show LIVE or OFF. "state" stays "built" for app builds that don't read "on".
STEPS = (
    ("M1", "Day log", "built", "l9", "Your typed messages and her replies, kept one day in today.db, never sent to Drive."),
    ("M2", "Chats and her replies", "built", "l9", "Her finished replies and which chat each message was in."),
    ("M3", "Dream", "built", "l9.dream", "Each night at %s a stronger model writes a dream report and grades her."
                                         % rtime.clock12("03:30")),
    ("M4", "Dream saves memories", "built", "l9.dream_live", "With switch 9.4 on: saves her memories, archives the day "
                                                            "(3 nights), clears it."),
    ("M5", "Recall", "built", "l9.recall", "What she knows about you goes into her replies, plus one question in casual "
                                           "chat."),
    ("M6", "Memory screen", "built", None, "See, edit, forget and delete what she remembers; drop her questions."),
)


def _step(i, t, st, sw, w):
    import rivia_toggles as toggles
    return {"id": i, "title": t, "state": st, "switch": sw, "on": True if sw is None else toggles.runs(sw), "what": w}


def _err(status, code, msg):
    return JSONResponse({"ok": False, "code": code, "error": msg}, status_code=status)


def view():
    import rivia_memory as memory
    import rivia_toggles as toggles
    out = {"ok": True, "on": toggles.runs("l9"), "keeps": {"raw_days": 1, "archive_nights": 3},
           "dream_at": "03:30", "steps": [_step(*s) for s in STEPS], "saves_on": toggles.runs("l9.dream_live")}
    try:
        out["counts"] = memory.counts()
    except Exception as e:  # noqa: BLE001
        out["counts"] = None
        out["problem"] = "couldn't count the memory databases (%s)" % type(e).__name__
    from adaptive import bridge
    if out["counts"] is not None and bridge.enabled():
        extra, pending = bridge.items(time.time())
        out["counts"]["memories"] += len(extra)
        out["counts"]["open_questions"] += len(pending)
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


# ---------- M5 recall ----------

PROFILE_MAX = 12
PROFILE_CHARS = 1400
HITS_MAX = 5
TODAY_HITS_MAX = 3
LINE_CHARS = 220
QUESTION_GAP_S = 30 * 60      # a question shown in the last half hour isn't shown again yet
QUESTION_SHOWS = 3            # shown this many times without an answer: it expires
KIND_ORDER = {"self": -1, "lesson": 0, "person": 1, "preference": 2, "fact": 3, "event": 4}
SELF_MAX = 8
SELF_CHARS = 900
# The phone (MemoryLine.TEXT_MAX) drops the whole memory block above its limit; context_view stays under it.
# Apps up to v104 allow 4000 and don't say so. A newer app sends ?mem_max=8000 on /phone/v1/turn/context (Jordan,
# Dec 18: raise the app's limit); the server accepts mem_max between TEXT_MAX and TEXT_MAX_HIGH.
TEXT_MAX = 4000
TEXT_MAX_HIGH = 8000
# T265 (Dec 24): a fast live call. Google answers less than a second after he stops talking, so nothing can be looked up for the question he
# just asked: everything she remembers comes along from the start (?live=1), and what he wrote lately in other chats.
TEXT_MAX_LIVE = 16000
LIVE_LATELY_MAX = 20
LIVE_LATELY_S = 24 * 3600
LIVE_LATELY_HEAD = "What he said to you lately in other chats (single lines; other things were said in between):\n"
LIVE_TOLD_HEAD = "What he told you to remember, the newest first:\n"
LIVE_SELF_HEAD = "More of what Jordan has told you about yourself:\n"
LIVE_REST_HEAD = "More of what you remember about him:\n"


def mem_limit(raw, live=False):
    """The memory limit a phone asked for (?mem_max=), clamped to [TEXT_MAX, TEXT_MAX_HIGH] (a live call: TEXT_MAX_LIVE); None when absent/odd."""
    try:
        v = int(str(raw).strip())
    except (TypeError, ValueError):
        return None
    return max(TEXT_MAX, min(v, TEXT_MAX_LIVE if live else TEXT_MAX_HIGH))
# Dec 4 (Jordan: "yes add both before tonight's dream"): plain facts about her that are always true, so she never has
# to guess how she's built. They go first in her memory block whenever recall (9.3) is on.
# Refactor piece 9: the sentence listing her current tools is built from rivia_registry so it can't go stale.
_SELF_FACTS_HEAD_A = (
    "About yourself, always true: you are Rivia. Your thinking runs on Google's Gemini, in the cloud, not on the "
    "tablet. Jordan's Galaxy Tab S7+ runs your server: it keeps your mood, how you sound, your skills and your "
    "memory, and adds them to your instructions before each reply. "
)
# T122 (B2): this sentence is only said while the dream switch (l9.dream) runs; otherwise _DREAM_OFF_SENTENCE.
_DREAM_SENTENCE = (
    "Each night your dream (a stronger Gemini model) "
    "sorts the day into what you remember, so you keep memories across chats. "
)
_DREAM_OFF_SENTENCE = (
    "Your nightly dream is switched off right now, so today's chats are not being sorted into memories. "
)
_SELF_FACTS_HEAD_B = (
    "When the tablet offers you tools in a "
    "reply, you can use them: "
)
# The complete original head (dream sentence included), word for word.
_SELF_FACTS_HEAD = _SELF_FACTS_HEAD_A + _DREAM_SENTENCE + _SELF_FACTS_HEAD_B
_SELF_FACTS_TAIL = (
    " They can't open files, change settings, restart or fix anything; if he "
    "asks for that, say you can't yet. When Jordan sends a photo or a screenshot of his screen, you see it with his "
    "message: say what you actually see, and say so when you can't make something out. You can't see your own code; "
    "when you're unsure how part of you works, say so and ask him."
)


def _speaking_up_sentence():
    """Decision 48/49: whether she may bring things up herself, with her LIVE quiet hours."""
    import rivia_speak as speak
    import rivia_toggles as toggles
    if toggles.runs("speak.on_own"):
        quiet = speak.get_settings()
        return (
            "You can bring things up yourself: topics you want to raise wait in your talk queue, Jordan gets one "
            '"Rivia wants to talk" notification, and with his headphones in and nothing blocking you may say them. '
            "Your quiet hours are %s-%s New York time, and a topic he ignores waits until he asks. "
        ) % (rtime.clock12(quiet["quiet_start"]), rtime.clock12(quiet["quiet_end"]))
    return "You only speak when Jordan messages you. "


# T122 (B3): her mood and her tools, stated honestly.
_MOOD_TOOLS_SENTENCE = (
    "You have moods: the tablet works out how you feel from what happens and adds it before each reply; when "
    "nothing is pulling at you, you're calm. "
    "When Jordan asks what you can do or which tools you have, call my_tools instead of answering from memory. "
    "When he asks how you are, why you feel the way you do, or how the tablet or server is doing, call check_myself "
    "first, and don't say things are running smoothly unless it shows no recent errors. "
    "When he tells you to remember or forget something, the tablet does it. An older memory he can edit or "
    "delete on the Memory screen in the Rivia app. Never say you can't do what a tool did or what was dropped. "
)

_CHECKIN_SENTENCE = (
    "Say he's been sounding a certain way or using certain words only when a saved check-in supports it. "
    "For proof or 'like what?', call checkin_evidence and quote its record. Say when no proof is saved. "
)


_LADDER = {
    1: "you file triggers he asks for and they wait for his yes",
    2: "you may also suggest triggers",
    3: "you may also add simple talk triggers and must say so",
}


def _howto_sentence():
    """Dec 20 (T143 talk test): the live trigger ladder level, and never invent app screens or switches."""
    try:
        import rivia_context
        level = rivia_context.trigger_level()
    except Exception:  # noqa: BLE001
        level = 1
    return "Trigger ladder: level %d (%s). " % (level, _LADDER.get(level, _LADDER[1]))


def _dream_on():
    try:
        import rivia_toggles as toggles
        return bool(toggles.runs("l9.dream"))
    except Exception:  # noqa: BLE001
        return False


PLAN_GUIDANCE = (
    "Start a draft with change_plugin_draft as soon as he asks for recurring or related tasks. "
    "Use request_blueprint only for missing abilities. Claim changes only when a tool made them. "
)

_BACKGROUND_SENTENCE = (
    # Decision 50 (Dec 18): first person about her own work; agents only when he asks how.
    "For background work (routines, checks, dreams or coding), talk about it as your own doing and "
    "don't bring up what's behind it, such as agents, unless Jordan asks about it, and then answer truthfully. "
)


def self_facts():
    """Plain facts about Rivia, built at call time: speaking up (live settings), blueprints, and her current tool list
    from rivia_registry. Not limited by SELF_CHARS (that budget is for the dream's 'self' memories)."""
    import rivia_registry as registry
    head = _SELF_FACTS_HEAD if _dream_on() else _SELF_FACTS_HEAD_A + _DREAM_OFF_SENTENCE + _SELF_FACTS_HEAD_B
    return (head + registry.self_facts_tools_clause() + _SELF_FACTS_TAIL + " "
            + _speaking_up_sentence() + PLAN_GUIDANCE + _BACKGROUND_SENTENCE + _MOOD_TOOLS_SENTENCE
            + _CHECKIN_SENTENCE + _howto_sentence()).rstrip()


def __getattr__(name):
    # T122: SELF_FACTS follows the live switches (l9.dream, speaking up), so it is built on each read, not at import.
    if name == "SELF_FACTS":
        return self_facts()
    raise AttributeError("module %r has no attribute %r" % (__name__, name))


def recall_on():
    try:
        import rivia_toggles as toggles
        return toggles.runs("l9.recall")
    except Exception:  # noqa: BLE001
        return False


def _units(t):
    """Length as the phone counts it (Kotlin String.length: UTF-16 code units)."""
    return len(t.encode("utf-16-le")) // 2


def _fit_units(t, n):
    """t cut to at most n UTF-16 units (never splits a character); unchanged when it already fits."""
    if _units(t) <= n:
        return t
    out, used = [], 0
    for ch in t:
        w = _units(ch)
        if used + w > n - 1:
            break
        out.append(ch)
        used += w
    return "".join(out) + "\u2026"


def _situation_line(now=None):
    """rivia_context.situation_line(), or "" (module absent, switch off, error, or a line the phone would drop)."""
    try:
        import rivia_context as ctx
        line = ctx.situation_line(now)
    except Exception:  # noqa: BLE001
        return ""
    if not isinstance(line, str) or "fear" in line.lower() or "scared" in line.lower():
        return ""
    return " ".join(line.split())[:240]


def _health_line(now=None, *, private=False, record=True):
    """Wave 2 (T173): one plain line from his daily health totals, or "" (switch off, nothing notable, private chat)."""
    if type(private) is not bool or private:
        return ""
    try:
        import rivia_health_data as health_data
        line = health_data.context_line(now, private=private, record=record)
    except Exception:  # noqa: BLE001
        return ""
    if not isinstance(line, str) or "fear" in line.lower() or "scared" in line.lower():
        return ""
    return " ".join(line.split())


def _cut(t, n=LINE_CHARS):
    t = " ".join((t or "").split())
    return t if len(t) <= n else t[:n - 1] + "\u2026"


def _clock(at):
    """h:mm AM/PM in Jordan's day (New York), no leading zero."""
    import rivia_memory as memory
    from datetime import datetime
    d = datetime.fromtimestamp(float(at), memory.TZ)
    return "%d:%02d %s" % (d.hour % 12 or 12, d.minute, "AM" if d.hour < 12 else "PM")


# T124 (from T123): the lines alone weren't enough; she still said "right after that" across a gap.
EARLIER_TODAY_HEAD = (
    "Earlier today (word for word):\n"
    "(Each line starts with its time. A (...) line means other talk happened in between, so never say one line came "
    "right after another across it, and don't add anything the lines don't say. Give the times when they help.)\n"
)
# A single timed quote has no gap markers to explain.
EARLIER_TODAY_SHORT = "Earlier today (word for word):\n(One timed line. Never infer what came before or after.)\n"
# T243 (9): asked "did I tell you in this chat", she said yes about a line from another chat. Used only when a line is
# marked. The tight heads make up for the marks, so a block that fitted without them still fits with them.
OTHER_CHAT_NOTE = "(A line marked \"in another chat\" was not said in this chat.)\n"
OTHER_CHAT_TIGHT = (
    "Earlier today (word for word):\n"
    "(Timed lines. (...) is a gap: never call lines back to back across it, and don't add to them. "
    "\"In another chat\" means not said in this chat.)\n"
)
OTHER_CHAT_SHORT = "Earlier today (word for word):\n(Not from this chat. Add nothing.)\n"


def earlier_today_lines(hits):
    """T122 (B1): the 'Earlier today' lines in day order, each with its time; a '(...)' line sits between two lines
    that were not next to each other in the day log, so she never takes them for back to back. "pos" (the row's place
    in the day log by time, set by context_view) decides adjacency; without it, the row id does. A line from a chat known
    to be another one than he's writing in ("elsewhere", set by context_view) says so right after its time."""
    out, prev = [], None
    for h in sorted(hits, key=lambda x: (float(x["at"]), x["id"])):
        place = h.get("pos", h["id"])
        if prev is not None and abs(place - prev) != 1:
            out.append("(...)")
        who = "He said" if h["kind"] == "message" else ("You did" if h["kind"] == "tool" else "You said")
        if h.get("elsewhere"):
            who = "in another chat, " + who[0].lower() + who[1:]
        out.append("- %s, %s: %s" % (_clock(h["at"]), who, _cut(h["text"])))
        prev = place
    return "\n".join(out)


def _earlier_today(hits, fits, beside=""):
    """The whole block with the fullest head that still fits, or "". A single line may use the short head beside adaptive
    guidance (`beside`), so both are kept when there's little room."""
    marked = any(h.get("elsewhere") for h in hits)
    heads = [EARLIER_TODAY_HEAD + OTHER_CHAT_NOTE, OTHER_CHAT_TIGHT] if marked else [EARLIER_TODAY_HEAD]
    if len(hits) == 1 and (marked or beside):
        heads.append(OTHER_CHAT_SHORT if marked else EARLIER_TODAY_SHORT)
    lines = earlier_today_lines(hits)
    return next((head + lines for head in heads if fits(head + lines)), "")


def _lately(tcon, gone, chat_id, now):
    """What he said in the last day outside this chat, newest first: [(event id, line)]. Only when both chats are known."""
    from adaptive import bridge
    import rivia_memory as memory
    today, out = memory._day(now), []
    if not chat_id:
        return out
    for row, at, text in tcon.execute("select id, at, text from events where kind = 'message' and at > ? and chat_id <> ? "
                                      "order by at desc, id desc", (now - LIVE_LATELY_S, chat_id)):
        if len(out) < LIVE_LATELY_MAX and text not in (bridge.PRIVATE, bridge.COMMAND) and not gone.hides(text, row):
            out.append((row, "- %s%s: %s" % ("" if memory._day(at) == today else "yesterday ", _clock(at), _cut(text))))
    return out


def context_view(after=None, now=None, record=True, limit=None, private=False, live=False, chat=None):
    """M5: the memory block for one reply. Never raises; {"ok", "on", "text", "counts"}; text "" when there's nothing
    (or recall is off). record=False (a preview) changes nothing. live: for a fast live call in the chat `chat`, with everything she
    remembers instead of the usual selection."""
    if private:
        return {"ok": True, "on": True,
                "text": "This is a private chat: you have no memories here and nothing is saved.",
                "counts": {"profile": 0, "hits": 0, "today": 0, "question": 0}}
    import rivia_memory as memory
    now = time.time() if now is None else now
    out = {"ok": True, "on": recall_on(), "text": "", "counts": {"profile": 0, "hits": 0, "today": 0, "question": 0}}
    from adaptive import bridge
    if bridge.private(after):
        out["on"] = False
    if not out["on"]:
        return out
    try:
        his = ""
        chat_id = None
        channel = "unknown"
        tcon = memory.today_open()
        try:
            if after:
                r = tcon.execute("select text, at, chat_id, meta from events where kind = 'message' and message_id = ?",
                                 (after,)).fetchone()
                his = r[0] if r else ""
                chat_id = r[2] if r else None
                # Use the channel of this message, never a previous turn in the same chat.
                if r and r[3] and bridge.enabled():
                    try:
                        meta = json.loads(r[3])
                    except (ValueError, TypeError, RecursionError):
                        meta = None
                    if isinstance(meta, dict) and meta.get("channel") in ("voice", "text"):
                        channel = meta["channel"]
            # T243 (10): what he asked her to forget is left out of everything below, from this very reply on.
            gone = memory.forgotten(tcon)
            lately = _lately(tcon, gone, chat_id or chat, now) if live else []
            more = 40 if gone else 0            # look further, so what's left out doesn't crowd out the rest
            # Masked control text has no relevance to lexical or semantic recall.
            lookup = his if not perf.fast() or his not in (bridge.COMMAND, bridge.PRIVATE) else ""
            today = [h for h in memory.search_today(tcon, lookup, limit=TODAY_HITS_MAX + 4 + more,
                                                    skip_web_note=True, prefer_chat=chat_id if perf.fast() else None)
                     if h["kind"] in ("message", "reply", "tool") and not gone.hides(h["text"], h["id"])
                     and not (h["kind"] == "reply" and memory.is_web_reply_note(h["text"]))][:TODAY_HITS_MAX + 4] if lookup else []
            if today:
                # Compute adjacency by event time, including late copies, in one round trip.
                ids = [h["id"] for h in today]
                meta = {row[0]: row[1:] for row in tcon.execute(
                    "select e.id, e.chat_id, (select count(*) from events p where "
                    "p.at < e.at or (p.at=e.at and p.id<e.id)) from events e where e.id in (%s)"
                    % ",".join("?" * len(ids)), ids)}
                for h in today:
                    in_chat, h["pos"] = meta.get(h["id"], (None, h["id"]))
                    h["elsewhere"] = bool(chat_id and in_chat and in_chat != chat_id)
        finally:
            tcon.close()
        mcon = memory.memory_open()
        try:
            prof = mcon.execute("select id, kind, text, about, happened, confidence from memories where status = "
                                "'active'").fetchall()
            prof = [r for r in prof if not gone.hides("%s %s" % (r[2], r[3] or ""))]
            prof.sort(key=lambda r: (KIND_ORDER.get(r[1], 9), -float(r[5] or 0), -r[0]))
            selves, used, size = [], [], 0
            for mid, kind, text, about, happened, conf in [r for r in prof if r[1] == "self"][:SELF_MAX]:
                line = "- " + _cut(text)
                if size + len(line) > SELF_CHARS:
                    break
                selves.append(line)
                used.append(mid)
                size += len(line)
            lines, size = [], 0
            for mid, kind, text, about, happened, conf in [r for r in prof if r[1] != "self"][:PROFILE_MAX]:
                line = "- %s%s" % (_cut(text), " (%s)" % happened if happened else "")
                if size + len(line) > PROFILE_CHARS:
                    break
                lines.append(line)
                used.append(mid)
                size += len(line)
            raw_hits = [h for h in memory.search_memories(mcon, lookup, limit=HITS_MAX + PROFILE_MAX + more,
                                                            prefer_exact=perf.fast())
                        if not gone.hides("%s %s" % (h["text"], h["about"] or ""))] if lookup else []
            hits = [h for h in raw_hits if h["id"] not in used][:HITS_MAX]
            about = memory.names_in(his)
            proj_hits = [h for h in raw_hits if about & memory.names_in("%s %s" % (h["text"], h["about"] or ""))]
            # 9.5 (Dec 4): memories close in meaning, found on the tablet, merged after the word matches
            if lookup and (not perf.fast() or len(hits) < HITS_MAX):
                try:
                    import rivia_embed as embed
                    if embed.available():
                        if not perf.fast() and not embed.background_indexing():
                            embed.index(mcon, limit=5)
                        seen = set(used) | {h["id"] for h in hits}
                        proj_seen = {h["id"] for h in proj_hits}
                        with perf.stage("semantic"):
                            matches = embed.search(mcon, lookup, limit=HITS_MAX + more)
                        for h in matches:
                            if gone.hides("%s %s" % (h["text"], h.get("about") or "")):
                                continue
                            if h["id"] not in proj_seen:
                                proj_hits.append(h)
                                proj_seen.add(h["id"])
                            if h["id"] not in seen and len(hits) < HITS_MAX:
                                hits.append(h)
                                seen.add(h["id"])
                                h["by_meaning"] = True   # counted after fitting (only the ones she sees)
                except Exception:  # noqa: BLE001
                    pass
            q = None
            if record:
                mcon.execute("update questions set status = 'expired', closed_at = ? where status = 'open' and "
                             "(expires_at < ? or shown >= ?)", (now, now, QUESTION_SHOWS))
            row = next((r for r in mcon.execute("select id, text, created_at from questions where status = 'open' "
                                                "order by priority, created_at") if not gone.hides(r[1])), None)
            last_shown = float(store_meta(mcon, "question_shown_at") or 0)
            if row and now - last_shown >= QUESTION_GAP_S:
                q = row
            # last_used and the question's show are recorded after fitting, for what she really sees.
            self_pairs = list(zip(used[:len(selves)], selves))
            prof_pairs = list(zip(used[len(selves):], lines))
        finally:
            mcon.close()
        t = []
        if today:
            his_now = " ".join(his.split())
            t = [h for h in today if " ".join(h["text"].split()) != his_now][:TODAY_HITS_MAX]
        # The phone drops the WHOLE block when it is longer than TEXT_MAX (MemoryLine.TEXT_MAX), so it must fit.
        # Kept by importance: her self-facts always, then memories related to what he just said, earlier today, what
        # he told her about herself (line by line), the queued question, and last the profile (line by line).
        # Shown in the usual order.
        # Lengths are UTF-16 units, as the phone's Kotlin String.length counts them (an emoji is 2).
        cap = limit or TEXT_MAX
        self_facts_text = _fit_units(self_facts(), cap)
        room = [cap - _units(self_facts_text)]

        def fits(text):
            need = _units(text) + 2  # the "\n\n" joiner
            if need <= room[0]:
                room[0] -= need
                return True
            return False

        def fit_lines(head, items, render=lambda x: x):
            kept = []
            for it in items:
                if _units(head + "\n".join(render(k) for k in kept + [it])) + 2 <= room[0]:
                    kept.append(it)
            return kept

        sel_head = "What Jordan has told you about yourself (trust these over guesses):\n"
        hit_head = "Memories related to what he just said:\n"
        prof_head = ("What you remember about him (you keep memories across chats; each night your dream sorts "
                     "the day, so older things are summaries):\n")
        sel_part = hit_part = today_part = prof_part = q_part = ""
        # Dec 19 (context awareness A3): one "Right now: ..." sentence from rivia_context, kept right after her
        # self-facts. "" when sensing is off, not built yet, or on any error (it never blocks her memory).
        situation = _situation_line(now)
        if situation and not fits(situation):
            situation = ""
        health = _health_line(now, private=False, record=record)
        if health and not fits(health):
            health = ""
        delivery = set()
        result = {}
        with perf.stage("adaptive"):
            extra, isolated = bridge.context(his, after, chat_id, now, room[0] - 2, record, delivery, result,
                                             channel=channel, hides=gone.hides if gone else None, live=live)
        if result:
            out["adaptive_result"] = result
        if "calm" in delivery:
            out["_adaptive_delivery"] = "overload" if "overload" in delivery else "calm"
        if isolated:
            out["text"] = extra
            return out
        if extra and not fits(extra):
            extra = ""
        # After adaptive memory has handled his message: what he says about a project there (finish, forget) counts here.
        proj_line, proj_count = "", 0
        try:
            import rivia_projects as projects
            proj_line, proj_count = projects.context_line(hits=proj_hits, hides=gone.hides, his=his, beside=extra)
        except Exception:  # noqa: BLE001
            pass
        if "?" in extra:
            q = None
        if bridge.enabled():
            t = [item for item in t if item["text"] not in (bridge.PRIVATE, bridge.COMMAND)]
        hit_line = lambda h: "- " + _cut(h["text"])  # noqa: E731
        kept_hits = fit_lines(hit_head, hits, hit_line)
        hit_lines = [hit_line(h) for h in kept_hits]
        if any(h.get("by_meaning") for h in kept_hits):
            out["counts"]["meaning"] = sum(1 for h in kept_hits if h.get("by_meaning"))
        if hit_lines:
            fits(hit_part := hit_head + "\n".join(hit_lines))
        today_part = _earlier_today(t, fits, extra) if t else ""
        if not today_part:
            t = []
        if live and not record:
            q = None                             # it comes with his first words, when it can be marked as shown
        self_pairs = fit_lines(sel_head, self_pairs, lambda p: p[1])
        selves = [p[1] for p in self_pairs]
        if selves:
            fits(sel_part := sel_head + "\n".join(selves))
        if q and not fits(q_part := ("Something you've been wanting to ask him. Only if he's just chatting and it "
                                     "fits; otherwise leave it for another time: " + _cut(q[1]))):
            q_part = ""
        prof_pairs = fit_lines(prof_head, prof_pairs, lambda p: p[1])
        lines = [p[1] for p in prof_pairs]
        if lines:
            fits(prof_part := prof_head + "\n".join(lines))
        lately_part, matched = "", {h["id"] for h in t}
        kept = fit_lines(LIVE_LATELY_HEAD, [line for row, line in lately if row not in matched])
        if kept:
            fits(lately_part := LIVE_LATELY_HEAD + "\n".join(reversed(kept)))
        # T168: projects line goes after self-facts and situation, but is dropped BEFORE memories when space is short.
        if proj_line and not fits(proj_line):
            proj_line = ""
        if record:
            ids = [p[0] for p in self_pairs + prof_pairs] + [h["id"] for h in kept_hits]
            if ids or q_part:
                mcon = memory.memory_open()
                try:
                    if ids:
                        mcon.execute("update memories set last_used = ? where id in (%s)" % ",".join("?" * len(ids)),
                                     [now] + ids)
                    if q_part:
                        # Checked again here, in one step: still open, and no other reply showed a question meanwhile.
                        mcon.execute("begin immediate")
                        last = float(store_meta(mcon, "question_shown_at") or 0)
                        cur = mcon.execute("update questions set shown = shown + 1 where id = ? and status = 'open'",
                                           (q[0],)) if now - last >= QUESTION_GAP_S else None
                        if cur is not None and cur.rowcount == 1:
                            store_meta(mcon, "question_shown_at", now)
                        else:
                            q_part = ""
                        mcon.execute("commit")
                finally:
                    mcon.close()
        parts = [p for p in (self_facts_text, situation, health, proj_line, extra, sel_part, prof_part, hit_part,
                             today_part, lately_part, q_part) if p]
        # T247: one "Off right now: ..." line as its own piece, placed after her self-facts (last in the block, so the
        # usual order self-facts, situation, projects, memories stays as it is). Only when the phone asked for 6000
        # units or more (every app since v105) and it fits in what is left AFTER everything else was fitted, so
        # nothing else moves or gets cut because of it. Older apps (4000) get exactly the block they got before.
        if limit is not None and limit >= 6000 and parts and parts[0] == self_facts_text:
            try:
                import rivia_registry as registry
                off_line = registry.switched_off_clause()
            except Exception:  # noqa: BLE001
                off_line = ""
            if off_line and _units(off_line) + 2 <= room[0]:
                parts.append(off_line)
                room[0] -= _units(off_line) + 2
            # How she finds the weather, by the same rule (his live call, Dec 24: "I can't check the live weather for you").
            if situation:
                import rivia_context as ctx
                hint = getattr(ctx, "TOWN_HINT", "")
                if hint and _units(hint) <= room[0]:
                    parts[parts.index(situation)] = situation + hint
                    room[0] -= _units(hint)
        if live:
            # Everything else she remembers, as far as there is room. (It doesn't count as used.)
            shown = {p[0] for p in self_pairs + prof_pairs} | {h["id"] for h in kept_hits}
            rest = [r for r in prof if r[0] not in shown]
            for head, items in ((LIVE_TOLD_HEAD, bridge.standing(now, gone.hides if gone else None)),
                                (LIVE_SELF_HEAD, ["- " + _cut(r[2]) for r in rest if r[1] == "self"]),
                                (LIVE_REST_HEAD, ["- %s%s" % (_cut(r[2]), " (%s)" % r[4] if r[4] else "") for r in rest if r[1] != "self"])):
                kept = []
                for line in items:
                    need = _units(line) + (1 if kept else _units(head) + 2)
                    if need <= room[0]:
                        kept.append(line)
                        room[0] -= need
                if kept:
                    parts.append(head + "\n".join(kept))
        out["text"] = "\n\n".join(parts)
        if t:
            out["counts"]["today"] = len(t)
        if proj_line:
            out["counts"]["projects"] = proj_count
        out["counts"].update(profile=len(lines), hits=len(hit_lines), question=1 if q_part else 0, self=len(selves))
        return out
    except Exception as e:  # noqa: BLE001
        import sys
        print("rivia memory: recall skipped (%s)" % type(e).__name__, file=sys.stderr)
        return out


def store_meta(con, key, value=None):
    import rivia_store as store
    if value is None:
        return store.get_meta(con, key)
    store.set_meta(con, key, value)
    return value


async def context_after(after=None, record=True, limit=None, live=False, chat=None):
    """M5 recall for one reply: waits up to 1.5 s for after to reach today.db, then runs context_view in a thread."""
    import asyncio
    if after and not perf.fast():
        # The words copy logs his message as it arrives; recall needs only that, not the Flash read, so it runs
        # alongside the mood line's wait instead of after it (Dec 4, with 9.5's search by meaning).
        import rivia_memory as memory
        for _ in range(15):
            tcon = memory.today_open()
            try:
                there = tcon.execute("select 1 from events where kind = 'message' and message_id = ?",
                                     (after,)).fetchone()
            finally:
                tcon.close()
            if there:
                break
            await asyncio.sleep(0.1)
    return await asyncio.to_thread(context_view, after, None, record, limit, live=live, chat=chat)


# ---------- M6 the memory screen ----------

def items_view(now=None):
    import rivia_memory as memory
    import rivia_dream as dream
    mcon = memory.memory_open()
    try:
        mcon.executescript(dream.SHADOW_SCHEMA)
        mems = [dict(zip(("id", "kind", "text", "about", "happened", "confidence", "created_at", "last_used"), r))
                for r in mcon.execute("select id, kind, text, about, happened, confidence, created_at, last_used "
                                      "from memories where status = 'active' order by id desc")]
        qs = [dict(zip(("id", "text", "why", "priority", "shown", "created_at"), r))
              for r in mcon.execute("select id, text, why, priority, shown, created_at from questions where status = "
                                    "'open' order by priority, created_at")]
        reps = [{"id": r[0], "night": r[1], "mode": r[2], "status": r[3], "lines": json.loads(r[4] or "[]"),
                 "counts": json.loads(r[5] or "{}")}
                for r in mcon.execute("select id, night, mode, status, lines, counts from dream_reports "
                                      "order by id desc limit 7")]
    finally:
        mcon.close()
    from adaptive import bridge
    extra, pending = bridge.items(time.time() if now is None else now)
    return {"ok": True, "memories": mems + extra, "questions": qs + pending, "reports": reps}


def handle_item(body, now=None):
    import rivia_memory as memory
    now = time.time() if now is None else now
    if not isinstance(body, dict) or set(body) - {"id", "action", "text"} or not isinstance(body.get("id"), int) \
            or body.get("action") not in ("forget", "delete", "edit"):
        return 400, {"ok": False, "code": "bad_request", "error": "send id and action (forget, delete or edit)"}
    text = body.get("text")
    if body["action"] == "edit" and (not isinstance(text, str) or not text.strip() or len(text) > 300):
        return 400, {"ok": False, "code": "bad_value", "error": "edit needs text, up to 300 characters"}
    if body["id"] < 0:
        from adaptive import bridge
        if bridge.enabled():
            return bridge.change(body, now)
    con = memory.memory_open()
    try:
        con.execute("begin immediate")
        said = con.execute("select text from memories where id = ?", (body["id"],)).fetchone()
        if not said:
            con.execute("rollback")
            return 404, {"ok": False, "code": "unknown", "error": "no such memory"}
        if body["action"] == "forget":
            con.execute("update memories set status = 'forgotten', updated_at = ? where id = ?", (now, body["id"]))
        elif body["action"] == "edit":
            con.execute("update memories set text = ?, updated_at = ? where id = ?", (text.strip(), now, body["id"]))
        else:   # delete: really gone (Jordan only); the change log keeps that it happened, not what it said
            con.execute("update memories set replaced_by = null where replaced_by = ?", (body["id"],))
            con.execute("delete from memories where id = ?", (body["id"],))
        con.execute("insert into changes(at, door, memory_id, action) values (?,?,?,?)",
                    (now, "app_screen", body["id"], body["action"]))
        con.execute("commit")
    finally:
        con.close()
    import rivia_embed
    rivia_embed.request_index()
    memory.put_away(said[0], text if body["action"] == "edit" else None)    # today's own lines still say it
    return 200, {"ok": True, "id": body["id"], "action": body["action"]}


def handle_question(body, now=None):
    import rivia_memory as memory
    now = time.time() if now is None else now
    if not isinstance(body, dict) or set(body) - {"id", "action"} or not isinstance(body.get("id"), int) \
            or body.get("action") != "drop":
        return 400, {"ok": False, "code": "bad_request", "error": "send id and action drop"}
    if body["id"] < 0:
        from adaptive import bridge
        if bridge.enabled():
            return bridge.change(body, now)
    con = memory.memory_open()
    try:
        n = con.execute("update questions set status = 'dropped', closed_at = ? where id = ? and status = 'open'",
                        (now, body["id"])).rowcount
        if n:
            con.execute("insert into changes(at, door, question_id, action) values (?,?,?,?)",
                        (now, "app_screen", body["id"], "dropped"))
    finally:
        con.close()
    return (200, {"ok": True}) if n else (404, {"ok": False, "code": "unknown", "error": "no such open question"})


async def items(request: Request):
    if request.method not in ("GET", "HEAD"):
        return _err(405, "method_not_allowed", "use GET")
    try:
        return JSONResponse(items_view())
    except Exception as e:  # noqa: BLE001
        return _err(500, "internal", type(e).__name__)


def _post(fn):
    async def endpoint(request: Request):
        if request.method != "POST":
            return _err(405, "method_not_allowed", "use POST")
        try:
            raw = await request.body()
            if len(raw) > 4096:
                return _err(413, "too_big", "body is over 4096 bytes")
            try:
                body = json.loads(raw or b"null")
            except ValueError:
                return _err(400, "bad_json", "body must be JSON")
            status, reply = fn(body)
            return JSONResponse(reply, status_code=status)
        except Exception as e:  # noqa: BLE001
            return _err(500, "internal", type(e).__name__)
    return endpoint


item = _post(handle_item)
question = _post(handle_question)


async def image(request: Request):
    """POST /phone/v1/turn/image. The request wrapper bounds the upload before dispatch."""
    import rivia_memory as memory
    if request.method != "POST":
        return _err(405, "method_not_allowed", "use POST")
    try:
        from rivia_turn_app import PRIVATE_ANSWER, request_private
        if request_private(request):
            return JSONResponse(PRIVATE_ANSWER)
        q = request.query_params
        try:
            at_ms = int(q["at"]) if "at" in q else None
        except ValueError:
            at_ms = None
        raw = getattr(request.state, "image_body", None)
        if raw is None:
            raw = b""
            async for chunk in request.stream():
                raw += chunk
                if len(raw) > memory.IMAGE_MAX:
                    return _err(413, "too_big", "a photo is at most %d bytes" % memory.IMAGE_MAX)
        from adaptive import bridge
        if bridge.private(q.get("message_id"), q.get("chat_id")):
            return _err(403, "private", "No image archive for a private chat")
        status, reply = memory.save_image(raw, q.get("message_id"), q.get("chat_id"), at_ms)
        return JSONResponse(reply, status_code=status)
    except Exception as e:  # noqa: BLE001
        return _err(500, "internal", type(e).__name__)


def routes():
    """What rivia_server hands build_app. Every method lands here (405 for the rest) so none falls through to the
    MCP mounts."""
    return [Route(SCREEN_PATH, card, methods=ALL_METHODS),
            Route(ITEMS_PATH, items, methods=ALL_METHODS),
            Route(ITEM_PATH, item, methods=ALL_METHODS),
            Route(QUESTION_PATH, question, methods=ALL_METHODS),
            Route(IMAGE_PATH, image, methods=ALL_METHODS)]
