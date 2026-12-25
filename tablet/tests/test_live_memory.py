"""A fast live call (T265, Dec 24 2026): Google answers less than a second after he stops talking, so there is no time to look anything up
for the question he just asked. Everything she remembers comes along from the start instead, and what he wrote today in other chats."""
import json
import os
import tempfile
import time
from datetime import datetime

tmp = tempfile.TemporaryDirectory()
os.environ.update(HOME=tmp.name, RIVIA_HOME=tmp.name, RIVIA_DIR=tmp.name, RIVIA_DOTDIR=tmp.name, RIVIA_DB=os.path.join(tmp.name, "auth.db"),
                  RIVIA_ADMIN_TOKEN_PATH=os.path.join(tmp.name, "admin.token"), RIVIA_MEMORY_LOG="1")
for k in ("RIVIA_CONNECTORS_DIR", "RIVIA_APPS_DIR"):
    os.environ.pop(k, None)

import _paths  # noqa: E402
_paths.add_code_to_path()

import rivia_memory as memory  # noqa: E402
import rivia_memory_app as mapp  # noqa: E402
import rivia_toggles as toggles  # noqa: E402
import rivia_turn_app as turn  # noqa: E402

COUNT = {"n": 0}


def ok(cond, label):
    assert cond, label
    COUNT["n"] += 1


def at(h, m):
    return datetime(2026, 12, 24, h, m, tzinfo=memory.TZ).timestamp()


NOW = at(15, 0)
toggles.set_switch("l9", True, door="app_button")


def remember(kind, text, status="active", confidence=0.8):
    con = memory.memory_open()
    cols = {r[1]: r for r in con.execute("pragma table_info(memories)")}
    row = {"kind": kind, "text": text, "status": status, "confidence": confidence, "created_at": NOW - 86400, "updated_at": NOW - 86400}
    row.update({c: "" for c, r in cols.items() if r[3] and r[4] is None and c not in row and not r[5]})
    mid = con.execute("insert into memories(%s) values(%s)" % (",".join(row), ",".join("?" * len(row))), list(row.values())).lastrowid
    con.commit()
    con.close()
    return mid


def say(kind, text, h, m, mid, chat, meta=None):
    con = memory.today_open()
    memory.add_event(con, kind, text, at=at(h, m), message_id=mid)
    con.execute("update events set chat_id = ?, meta = ? where message_id = ?", (chat, json.dumps(meta or {}), mid))
    con.commit()
    con.close()


def used():
    con = memory.memory_open()
    try:
        return {r[0] for r in con.execute("select id from memories where last_used is not null")}
    finally:
        con.close()


FACTS = ["Fact number %d is that the shelf in room %d holds %d boxes of screws and a label." % (i, i, i + 3) for i in range(24)]
SELVES = ["He told you that habit number %d of yours is a good one and he likes it." % i for i in range(14)]
for t in FACTS:
    remember("fact", t)
for t in SELVES:
    remember("self", t)
SISTER = remember("event", "His sister Marta lives in Bangor.", confidence=0.3)     # last in line for an ordinary reply
remember("fact", "An old fact that was replaced.", status="replaced")

# --- from the start of a call, before he has said anything ---------------------------------------------------------
usual = mapp.context_view(None, now=NOW, record=False, limit=8000)["text"]
call = mapp.context_view(None, now=NOW, record=False, limit=16000, live=True)
ok(sum(t in usual for t in FACTS) <= 12 and sum(t in usual for t in SELVES) <= 8, "an ordinary reply still gets the short selection")
ok(all(t in call["text"] for t in FACTS + SELVES), "a call has everything she remembers from the start")
ok("His sister Marta lives in Bangor." in call["text"] and "replaced" not in call["text"], "only what still holds")
ok(call["text"].count("\n- Fact number 3 ") == 1, "nothing twice")
of_her, of_him = (call["text"].split(head)[1].split("\n\n")[0] for head in (mapp.LIVE_SELF_HEAD, mapp.LIVE_REST_HEAD))
ok("habit" in of_her and "Fact number" not in of_her and "Fact number" in of_him and "habit" not in of_him,
   "what he told her about herself and what she knows about him keep their own headings")
ok(not used(), "looking at the start of a call changes nothing")

# --- what he wrote today in other chats ------------------------------------------------------------------------------
say("message", "The plumber is called Dave.", 9, 5, "a1", "typed")
say("reply", "Dave, got it.", 9, 6, "a2", "typed")
say("message", "I moved the dentist to Friday.", 11, 30, "a3", "typed")
say("message", "What time is it?", 14, 50, "b1", "call")
say("tool", "calendar_list_events", 11, 31, "t1", "typed")
from adaptive import bridge  # noqa: E402
say("message", bridge.PRIVATE, 12, 0, "p1", "other")
say("message", bridge.COMMAND, 12, 1, "p2", "other")
text = mapp.context_view(None, now=NOW, record=False, limit=16000, live=True, chat="call")["text"]
part = text.split(mapp.LIVE_LATELY_HEAD, 1)[1].split("\n\n", 1)[0].strip().split("\n")
ok(part == ["- 9:05 AM: The plumber is called Dave.", "- 11:30 AM: I moved the dentist to Friday."],
   "what he wrote today in other chats, with its time, in the order of the day; nothing of this chat, of hers, of a tool or private: %s" % part)
ok(mapp.LIVE_LATELY_HEAD not in mapp.context_view(None, now=NOW, record=False, limit=8000)["text"], "an ordinary reply looks it up instead")
say("message", "This one came without a chat.", 14, 20, "n1", None)
ok("came without a chat" not in mapp.context_view(None, now=NOW, record=False, limit=16000, live=True, chat="call")["text"], "a line whose chat nobody knows isn't called another chat")
ok(mapp.LIVE_LATELY_HEAD not in mapp.context_view(None, now=NOW, record=False, limit=16000, live=True)["text"], "and when the call's own chat isn't known, nothing is")
night = mapp.context_view(None, now=NOW + 10 * 3600, record=False, limit=16000, live=True, chat="call")["text"]
ok("- yesterday 11:30 AM: I moved the dentist to Friday." in night, "after midnight it says that it was yesterday")
ok("dentist" not in mapp.context_view(None, now=NOW + 30 * 3600, record=False, limit=16000, live=True, chat="call")["text"], "older lines stay out")

# --- the question she has been wanting to ask ---------------------------------------------------------------------------
con = memory.memory_open()
con.execute("insert into questions(text, why, priority, status, created_at, expires_at) values(?,?,?,?,?,?)", ("How was the boat show?", "", 1, "open", NOW - 60, NOW + 86400 * 9))
con.commit()
con.close()
ok("boat show" not in mapp.context_view(None, now=NOW, record=False, limit=16000, live=True)["text"], "not at the start, where nobody would note that she asked it")

# --- after he has said something -------------------------------------------------------------------------------------
say("message", "Where does my sister Marta live?", 14, 55, "b2", "call")
after = mapp.context_view("b2", now=NOW, record=True, limit=16000, live=True)
ok("Memories related to what he just said:\n- His sister Marta lives in Bangor." in after["text"], "what fits his last words stands first")
ok(after["text"].count("Marta lives in Bangor") == 1 and all(t in after["text"] for t in FACTS + SELVES), "and everything else is still there, once")
ok("How was the boat show?" in after["text"], "with his first words, as in an ordinary reply")
ok("The plumber is called Dave." in after["text"] and "What time is it?" not in after["text"].split(mapp.LIVE_LATELY_HEAD)[1],
   "the chat of the call is known from his message")
ok(SISTER in used() and len(used()) <= 21, "only what an ordinary reply would have shown counts as used: %d" % len(used()))

# --- adaptive memory: "remember for project ..." -----------------------------------------------------------------------
toggles.set_switch("l9.adaptive", True, door="app_button")


def tell(text, h, m, mid, chat="call", live=True):
    """His words as the phone sends them (POST turn/words), then what her next instruction gets."""
    body = {"message_id": mid, "chat_id": chat, "text": text}
    bridge.prepare(body)
    say("message", body["text"], h, m, mid, chat)
    return mapp.context_view(mid, now=at(h, m) + 1, record=True, limit=16000, live=live)


EVERYTHING = FACTS + SELVES
v = tell("Remember for project lantern: teal", 15, 1, "d1")
ok(v.get("adaptive_result", {}).get("status") == "saved", "the app gets the result and has her say it after her answer: %s" % v.get("adaptive_result"))
ok("Reply exactly" not in v["text"] and all(t in v["text"] for t in EVERYTHING), "but her instruction for the next answer isn't replaced by it")
ok("- lantern: teal (User, 2026-12-24)" in v["text"], "and she knows it from now on")
start = mapp.context_view(None, now=at(15, 2), record=False, limit=16000, live=True, chat="call")["text"]
ok("- lantern: teal (User, 2026-12-24)" in start, "also at the start of the next call")
v = tell("Remember for project swan: oak keel", 15, 3, "d2", chat="typed", live=False)
ok("Reply exactly with this result." in v["text"] and FACTS[0] not in v["text"], "an ordinary reply is still the tablet's own sentence")
v = tell("What color is project lantern?", 15, 4, "d3")
ok("verbatim" not in v["text"] and all(t in v["text"] for t in EVERYTHING) and "lantern: teal" in v["text"], "how to answer the last question isn't told for the next one")
v = tell("What did we say about project lantern on 2026-12-01?", 15, 5, "d4")
ok("no saved record for that date" not in v["text"] and all(t in v["text"] for t in EVERYTHING), "a question about a date doesn't empty her memory")
v = tell("Remember for project lantern: copper", 15, 6, "d5")
ok(v["adaptive_result"]["status"] == "conflict" and "lantern: teal" not in v["text"] and "lantern: copper" not in v["text"], "two accounts: she isn't given one as the truth")
v = tell("Forget project lantern", 15, 7, "d6")
ok(v["adaptive_result"]["status"] == "forgotten" and "lantern:" not in v["text"] and "- swan: oak keel" in v["text"], "forgotten is gone at once, the rest stays")
# Grok Bot's review (T267): two notes that disagree were both listed as something he told her to remember.
tell("Note for project garden: he prefers mornings", 15, 7, "d7")
ok("- project garden: he prefers mornings" in mapp.context_view(None, now=at(15, 8), record=False, limit=16000, live=True, chat="call")["text"], "one note is something she knows")
v = tell("Note for project garden: he prefers evenings", 15, 8, "d8")
start = mapp.context_view(None, now=at(15, 9), record=False, limit=16000, live=True, chat="call")["text"]
ok("prefers mornings" not in start and "prefers evenings" not in start and "- swan: oak keel" in start, "two notes that disagree stay out, like in an ordinary reply")
toggles.set_switch("l9.adaptive", False, door="app_button")
ok("oak keel" not in mapp.context_view(None, now=at(15, 8), record=False, limit=16000, live=True)["text"], "switched off: nothing of it")

# --- what he asked her to forget, and a lot of memories ----------------------------------------------------------------
say("message", "Forget about the plumber.", 14, 57, "b3", "call")
ok("Dave" not in mapp.context_view("b3", now=NOW, record=False, limit=16000, live=True)["text"], "what he asked her to forget is gone at once")
for i in range(300):
    remember("event", "Event number %d: he went to a place with a rather long name and came back late \U0001F600." % i, confidence=0.5)
big = mapp.context_view("b2", now=NOW, record=False, limit=16000, live=True)["text"]
ok(12000 < mapp._units(big) <= 16000, "a big memory fills the room and never more (the phone drops a block that is too long): %d" % mapp._units(big))
ok("Marta lives in Bangor" in big and all(t in big for t in SELVES), "the important things are still in it")

# --- the route -------------------------------------------------------------------------------------------------------
ok(mapp.mem_limit("16000") == 8000 and mapp.mem_limit("16000", live=True) == 16000 and mapp.mem_limit("99999", live=True) == 16000
   and mapp.mem_limit("x", live=True) is None, "only a call may ask for the big block")

from starlette.applications import Starlette  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402
client = TestClient(Starlette(routes=turn.routes()))


def get(query):
    # The wrapper that classifies private turns isn't part of this test; it sets this flag on every request.
    app = Starlette(routes=turn.routes())

    async def flagged(scope, receive, send):
        scope.setdefault("state", {})["is_private"] = "private=1" in query
        await app(scope, receive, send)
    return TestClient(flagged).get(turn.PATH + "?" + query).json()


time.time = lambda: NOW + 60     # the route asks the clock itself; everything above happened on the day of NOW
r = get("preview=1&live=1&chat=call&mem_max=16000")
ok(all(t in r["memory"]["text"] for t in FACTS) and "The dentist" not in r["memory"]["text"] and "I moved the dentist to Friday." in r["memory"]["text"],
   "GET turn/context?live=1 gives the whole block")
r = get("preview=1&mem_max=16000")
ok(mapp._units(r["memory"]["text"]) <= 8000 and mapp.LIVE_LATELY_HEAD not in r["memory"]["text"], "without live=1 it is the block as before")
r = get("private=1&live=1&chat=call&mem_max=16000")
ok("no memories here" in r["memory"]["text"] and "Marta" not in json.dumps(r), "a private chat never gets anything")

print("in a live call she knows everything from the start (%d checks)" % COUNT["n"])
