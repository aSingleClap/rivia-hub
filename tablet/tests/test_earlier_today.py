"""T122 (introspection B): 'Earlier today' lines carry their time and a '(...)' where the day skipped; her self-facts
follow the dream switch and say she has moods and should call my_tools."""
import os
import tempfile
from datetime import datetime

tmp = tempfile.TemporaryDirectory()
os.environ.update(
    HOME=tmp.name,
    RIVIA_HOME=tmp.name,
    RIVIA_DIR=tmp.name,
    RIVIA_DOTDIR=tmp.name,
    RIVIA_DB=os.path.join(tmp.name, "auth.db"),
    RIVIA_ADMIN_TOKEN_PATH=os.path.join(tmp.name, "admin.token"),
    RIVIA_MEMORY_LOG="1",
)
for k in ("RIVIA_CONNECTORS_DIR", "RIVIA_APPS_DIR"):
    os.environ.pop(k, None)

import _paths  # noqa: E402
_paths.add_code_to_path()

import rivia_memory as memory  # noqa: E402
import rivia_memory_app as mapp  # noqa: E402
import rivia_registry as registry  # noqa: E402
import rivia_toggles as toggles  # noqa: E402

COUNT = {"n": 0}


def ok(cond, label):
    assert cond, label
    COUNT["n"] += 1


def at(h, m):
    return datetime(2026, 12, 18, h, m, tzinfo=memory.TZ).timestamp()


toggles.set_switch("l9", True, door="app_button")

# --- unit: times and gaps -------------------------------------------------------------------------------------
hits = [
    {"id": 9, "at": at(14, 41), "kind": "message", "text": "late one"},
    {"id": 1, "at": at(9, 5), "kind": "message", "text": "early one"},
    {"id": 2, "at": at(9, 6), "kind": "reply", "text": "early answer"},
    {"id": 3, "at": at(0, 7), "kind": "tool", "text": "midnight tool"},
]
lines = mapp.earlier_today_lines(hits[:3]).split("\n")
ok(lines == ["- 9:05 AM, He said: early one", "- 9:06 AM, You said: early answer", "(...)",
             "- 2:41 PM, He said: late one"], "times shown (h:mm AM/PM), day order, gap marked only where it skipped")
ok(mapp.earlier_today_lines([hits[1], hits[2]]).count("(...)") == 0, "no (...) between adjacent lines")
# Codex review: adjacency follows the day log's time order ("pos"), not insertion ids (late-logged rows).
late = mapp.earlier_today_lines([{"id": 1, "pos": 0, "at": at(9, 0), "kind": "message", "text": "x"},
                                 {"id": 2, "pos": 2, "at": at(9, 10), "kind": "reply", "text": "y"}])
ok(late.count("(...)") == 1, "a row logged late between them in time still gives (...)")
near = mapp.earlier_today_lines([{"id": 1, "pos": 0, "at": at(9, 0), "kind": "message", "text": "x"},
                                 {"id": 7, "pos": 1, "at": at(9, 1), "kind": "reply", "text": "y"}])
ok(near.count("(...)") == 0, "rows next to each other in time get no (...) even with distant ids")
noon = mapp.earlier_today_lines([{"id": 1, "at": at(12, 0), "kind": "message", "text": "a"},
                                 {"id": 2, "at": at(0, 7), "kind": "tool", "text": "b"}])
ok("12:00 PM" in noon and "12:07 AM" in noon, "noon is 12:00 PM, just after midnight is 12:07 AM")
ok("(...)" not in noon, "ids 1 and 2 are adjacent even when the times are far apart")

# --- through context_view: a real day log ---------------------------------------------------------------------
con = memory.today_open()
memory.add_event(con, "message", "orthodontist visit is Thursday", at=at(9, 5), message_id="m1")
memory.add_event(con, "reply", "Noted, orthodontist on Thursday morning.", at=at(9, 6), message_id="r1")
memory.add_event(con, "message", "soup for lunch please", at=at(12, 0), message_id="m3")
memory.add_event(con, "message", "orthodontist wants x-rays", at=at(14, 41), message_id="m4")
memory.add_event(con, "message", "orthodontist question", at=at(15, 0), message_id="m5")
con.commit()
con.close()

view = mapp.context_view("m5", now=at(15, 1), record=False, limit=8000)
ok(view["on"], "recall is on")
block = view["text"].split(mapp.EARLIER_TODAY_HEAD, 1)[1].split("\n\n", 1)[0].split("\n")
ok(block == ["- 9:05 AM, He said: orthodontist visit is Thursday",
             "- 9:06 AM, You said: Noted, orthodontist on Thursday morning.",
             "(...)",
             "- 2:41 PM, He said: orthodontist wants x-rays"],
   "context_view shows times, and (...) only between the non-adjacent lines")
ok(view["counts"]["today"] == 3, "the count is of lines, not of (...) markers")

# --- self-facts: dream sentence follows l9.dream; two new sentences -----------------------------------------------
DREAM = "Each night your dream (a stronger Gemini model) sorts the day into what you remember"
OFF = "Your nightly dream is switched off right now, so today's chats are not being sorted into memories."
NEW_MOOD = ("You have moods: the tablet works out how you feel from what happens and adds it before each reply; when "
            "nothing is pulling at you, you're calm.")
NEW_TOOLS = "When Jordan asks what you can do or which tools you have, call my_tools instead of answering from memory."

toggles.set_switch("l9.dream", True, door="app_button")
on = mapp.self_facts()
ok(DREAM in on and OFF not in on, "dream on: the nightly dream sentence, not the off one")
ok(on.startswith(mapp._SELF_FACTS_HEAD + registry.self_facts_tools_clause() + mapp._SELF_FACTS_TAIL),
   "dream on: the original self-facts are the exact prefix")
ok(NEW_MOOD in on and NEW_TOOLS in on, "dream on: the moods and my_tools sentences are present")

toggles.set_switch("l9.dream", False, door="app_button")
off = mapp.self_facts()
ok(OFF in off and DREAM not in off and "Each night your dream" not in off, "dream off: only the switched-off sentence")
ok(NEW_MOOD in off and NEW_TOOLS in off, "dream off: the moods and my_tools sentences are still present")
ok(off.endswith("."), "the facts still end with a full stop")
ok(mapp.context_view(record=False)["text"].split("\n\n", 1)[0] == off, "the memory block uses the live facts")
toggles.set_switch("l9.dream", True, door="app_button")
ok(mapp.self_facts() == on, "dream back on: the facts are exactly as before")

print("earlier today lines are timed, the dream sentence follows its switch (%d checks)" % COUNT["n"])


# T124 (from T123): the block says what the times and (...) mean, and her self-facts send her to check_myself and to
# the Memory screen.
ok(mapp.EARLIER_TODAY_HEAD in view["text"], "the Earlier today block explains the times and the (...) gaps")
ok("never say one line came right after another across it" in mapp.EARLIER_TODAY_HEAD, "the gap rule is spelled out")
facts = mapp.self_facts()
ok("call check_myself first" in facts and "unless it shows no recent errors" in facts, "how-are-you -> check_myself")
ok("Memory screen in the Rivia app" in facts, "forgetting points to the Memory screen")
# T200 (point 3): repeating topics go to Memory Suite; she never says she can't do what worked or was dropped.
ok("Memory Suite, under Things she brings up" in facts and "remember or forget something, the tablet does it" in facts
   and "Never say you can't do what a tool did or what was dropped" in facts,
   "self-facts: topics are added in Memory Suite, and what worked is never called impossible")
for _n in ("my_followups", "track_promise"):
    ok("Memory Suite, under Things she brings up" in registry.entry_by_name(_n).description,
       "%s text sends repeating topics to Memory Suite" % _n)
ok("never say you can't once it worked" in registry.entry_by_name("close_followup").description,
   "close_followup text: never say can't once it worked")
print("T124 checks ok")

# Memory fit (from T125): the phone drops the whole block above MemoryLine.TEXT_MAX (4000), so context_view must fit,
# keeping her self-facts and dropping the least important parts first.
ok(mapp.TEXT_MAX == 4000, "the server's limit matches the phone's MemoryLine.TEXT_MAX")
mcon = memory.memory_open()
try:
    for i in range(40):
        mcon.execute("insert into memories(kind, text, about, happened, confidence, status, created_at, updated_at) "
                     "values ('fact', ?, 'jordan', '', 0.9, 'active', ?, ?)",
                     ("Jordan detail number %d: " % i + "x" * 200, at(8, 0), at(8, 0)))
    for i in range(10):
        mcon.execute("insert into memories(kind, text, about, happened, confidence, status, created_at, updated_at) "
                     "values ('self', ?, 'rivia', '', 0.9, 'active', ?, ?)", ("Self note %d: " % i + "y" * 150, at(8, 0), at(8, 0)))
    mcon.commit()
finally:
    mcon.close()
big = mapp.context_view("m5", now=at(15, 1), record=False)
ok(big["ok"] and 0 < mapp._units(big["text"]) <= mapp.TEXT_MAX, "a full memory still fits the phone (%d chars)" % len(big["text"]))
ok(big["text"].startswith(mapp.self_facts()), "her self-facts always stay, first")
_cap = mapp.TEXT_MAX
mapp.TEXT_MAX = 10 ** 6
roomy = mapp.context_view("m5", now=at(15, 1), record=False)
mapp.TEXT_MAX = _cap
# ACCEPTED (Jordan/coordinator, Dec 22): phones older than v105 send no mem_max and keep the legacy 4000 cap, so they may
# lose the "Earlier today" block (and near 8000 units a profile line) now that her self-description is longer. Current
# phones send 8000, so the tests below use the raised limit on purpose.
# Wave 1 (Dec 22): her tool list grew by four tools and "Right now" can say location is off, so at the legacy 4000 cap
# nothing is left for Earlier today once the profile is long (an app older than v105, which sends no mem_max). With
# 100 more units it is kept ahead of the profile, as before; current phones send 8000 (checked below).
mid = mapp.context_view("m5", now=at(15, 1), record=False, limit=4100)
ok("Earlier today (word for word):" in mid["text"] and mid["counts"]["profile"] < roomy["counts"]["profile"],
   "earlier today is kept ahead of the long profile (cap 4100: the profile is still cut)")
ok("Earlier today (word for word):" in mapp.context_view("m5", now=at(15, 1), record=False, limit=8000)["text"],
   "and with the 8000 current phones send it is there too")
ok(len(roomy["text"]) > _cap, "without the limit this memory would be too long for the phone (%d)" % len(roomy["text"]))
ok(big["counts"]["profile"] < roomy["counts"]["profile"],
   "fitting really drops profile lines (%d of %d kept)" % (big["counts"]["profile"], roomy["counts"]["profile"]))
ok(big["counts"]["self"] == roomy["counts"]["self"] or big["counts"]["profile"] == 0,
   "her self notes go only after the whole profile is gone (%d of %d self kept)" % (big["counts"]["self"],
                                                                                 roomy["counts"]["self"]))
# record=True marks as used only the memories she really sees.
mcon = memory.memory_open()
try:
    mcon.execute("update memories set last_used = null")
    mcon.commit()
finally:
    mcon.close()
rec = mapp.context_view("m5", now=at(15, 2), record=True, limit=8000)
mcon = memory.memory_open()
try:
    marked = mcon.execute("select count(*) from memories where last_used is not null").fetchone()[0]
finally:
    mcon.close()
shown = rec["counts"]["profile"] + rec["counts"]["self"] + rec["counts"]["hits"]
ok(marked == shown, "only the memories she sees are marked used (%d marked, %d shown)" % (marked, shown))
mcon = memory.memory_open()
try:
    marked_texts = [r[0] for r in mcon.execute("select text from memories where last_used is not null")]
finally:
    mcon.close()
ok(all(mapp._cut(x)[:60] in rec["text"] for x in marked_texts), "every memory marked used is in the block she got")

# A question that doesn't fit is not marked shown and doesn't start the cooldown.
mcon = memory.memory_open()
try:
    mcon.execute("insert into questions(text, priority, created_at, expires_at) values (?, 1, ?, ?)",
                 ("Do you still want to repaint the hallway?", at(8, 0), at(23, 0)))
    mcon.commit()
    mapp.store_meta(mcon, "question_shown_at", 0)
finally:
    mcon.close()
_cap = mapp.TEXT_MAX
mapp.TEXT_MAX = mapp._units(mapp.self_facts()) + 10   # room for nothing but her self-facts
tight = mapp.context_view("m5", now=at(15, 3), record=True)
mapp.TEXT_MAX = _cap
mcon = memory.memory_open()
try:
    qshown = mcon.execute("select shown from questions where text like 'Do you still want to repaint%'").fetchone()[0]
    qlast = float(mapp.store_meta(mcon, "question_shown_at") or 0)
finally:
    mcon.close()
ok(tight["counts"]["question"] == 0 and qshown == 0 and qlast == 0,
   "a question cut to fit isn't marked shown and starts no cooldown")
mapp.TEXT_MAX = 10 ** 6   # room for everything, so the question fits
roomq = mapp.context_view("m5", now=at(15, 4), record=True)
mapp.TEXT_MAX = _cap
mcon = memory.memory_open()
try:
    qshown = mcon.execute("select shown from questions where text like 'Do you still want to repaint%'").fetchone()[0]
finally:
    mcon.close()
ok(roomq["counts"]["question"] == 1 and "repaint the hallway" in roomq["text"] and qshown == 1,
   "a question that fits is shown and marked once")
ok(mapp._units("a\U0001F600") == 3, "length counts UTF-16 units like the phone (an emoji is 2)")
ok(mapp._units(mapp._fit_units("\U0001F600" * 3000, 4000)) <= 4000, "an over-long text is cut to the phone's units")
ok(mapp._units(mapp.self_facts()) <= 3500, "self-facts leave room for memories (%d units; phones send mem_max=8000 since v105, Dec 20)" % mapp._units(mapp.self_facts()))
print("memory fit checks ok")


# mem_max (Jordan, Dec 18): a newer app allows 8000, so the whole memory fits there.
ok(mapp.mem_limit(None) is None and mapp.mem_limit("8000") == 8000 and mapp.mem_limit("20000") == 8000
   and mapp.mem_limit("1") == 4000 and mapp.mem_limit("x") is None, "mem_limit clamps to 4000..8000")
wide = mapp.context_view("m5", now=at(15, 5), record=False, limit=8000)
ok(4000 < mapp._units(wide["text"]) <= 8000 and wide["counts"]["profile"] > big["counts"]["profile"],
   "with 8000 she gets more of the profile (%d vs %d lines, %d units)" % (wide["counts"]["profile"],
                                                                         big["counts"]["profile"],
                                                                         mapp._units(wide["text"])))
ok(mapp._units(mapp.context_view("m5", now=at(15, 5), record=False)["text"]) <= 4000,
   "without mem_max it still fits an older app")
print("mem_max checks ok")


# Dec 19 (context awareness A3): the "Right now" line sits right after her self-facts; absent module or a bad line
# leaves the block as before.
import sys as _sys  # noqa: E402
import types as _types  # noqa: E402
_fake = _types.ModuleType("rivia_context")
_fake.situation_line = lambda now=None: "Right now: Friday evening, 7:40 PM. He has headphones on (since 7:10)."
_sys.modules["rivia_context"] = _fake
try:
    with_sit = mapp.context_view("m5", now=at(15, 6), record=False)["text"]
    ok(with_sit.startswith(mapp.self_facts() + "\n\nRight now: Friday evening"), "situation line right after self-facts")
    _fake.situation_line = lambda now=None: "Right now: he sounds scared."
    ok("Right now" not in mapp.context_view("m5", now=at(15, 6), record=False)["text"],
       "a situation line the phone would drop is left out")

    def _boom(now=None):
        raise RuntimeError("x")
    _fake.situation_line = _boom
    ok("Right now" not in mapp.context_view("m5", now=at(15, 6), record=False)["text"], "an error leaves it out")
finally:
    _sys.modules.pop("rivia_context", None)
_sys.modules["rivia_context"] = None   # the module can't be imported (the real one exists since Dec 19)
try:
    ok("Right now" not in mapp.context_view("m5", now=at(15, 6), record=False)["text"], "no module, no line")
finally:
    _sys.modules.pop("rivia_context", None)
print("situation line checks ok")


# ================================================================================================================
# T243 (9 and 10): through the real routes. A Life is one made-up tablet folder; every sitting is a new server process,
# so there's a restart between them. Nothing real is reached: no key, no calendar, no network but loopback.
# ================================================================================================================
import json  # noqa: E402
import re  # noqa: E402
import secrets  # noqa: E402
import subprocess  # noqa: E402
import sys  # noqa: E402

SITTING = r'''
import json, os, socket, sys, threading, time, urllib.error, urllib.request
import _paths
_paths.add_code_to_path()
import uvicorn
import baseline, rivia_auth as ra, rivia_line_wait as lw, rivia_memory as memory, rivia_projects as projects
import rivia_reading as rd, rivia_server as rs, rivia_tools as tools

def no_network(*a, **k):
    raise RuntimeError("no network in tests")
baseline.HTTP, rd.CALENDAR = no_network, lambda a, b: []
APP = ra.mint_door_token("app", 1)["token"]
tools.reset_install()
with socket.socket() as s:
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
server = uvicorn.Server(uvicorn.Config(rs.public_app(), host="127.0.0.1", port=port, log_level="error"))
threading.Thread(target=server.run, daemon=True).start()
while not server.started:
    time.sleep(0.02)

def http(path, body=None):
    q = urllib.request.Request("http://127.0.0.1:%d/phone/v1/%s" % (port, path),
                               data=None if body is None else json.dumps(body).encode())
    q.add_header("authorization", "Bearer " + APP)
    q.add_header("content-type", "application/json")
    try:
        with urllib.request.urlopen(q, timeout=20) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise SystemExit("%s: %d %s" % (path, e.code, e.read().decode()))

def words(chat, text, **extra):
    mid = extra.pop("mid", None) or "h%d" % time.time_ns()
    body = {"message_id": mid, "text": text, "sent_at": int(time.time() * 1000), **extra}
    if chat:
        body["chat_id"] = chat
    http("turn/words", body)
    lw.mark_done(mid)
    return mid

out = []
for step, *a in json.loads(sys.argv[1]):
    time.sleep(0.004)
    if step == "switch":
        out.append(http("settings/toggles", {"id": a[0], "on": a[1]})["ok"])
    elif step == "he":                 # he writes in a chat; what her context for that reply says
        mid = words(*a[:2], **(a[2] if len(a) > 2 else {}))
        out.append(http("turn/context?mem_max=%s&after=%s" % (8000, mid))["memory"]["text"])
    elif step == "at4000":             # the same, on a phone with the old limit
        out.append(http("turn/context?after=" + words(*a))["memory"]["text"])
    elif step == "she":                # her finished reply
        body = {"message_id": "r%d" % time.time_ns(), "text": a[1], "at": int(time.time() * 1000), "tool_only": False}
        if a[0]:
            body["chat_id"] = a[0]
        out.append(http("turn/reply", body)["ok"])
    elif step == "private":
        words(None, a[0], private=True)
        out.append(http("turn/context?private=1&mem_max=8000"))
    elif step == "memory":
        con = memory.memory_open()
        con.execute("insert into memories(kind, text, about, confidence, created_at, updated_at) values (?,?,?,0.9,1,1)", a)
        con.close()
        out.append(True)
    elif step == "question":
        con = memory.memory_open()
        con.execute("insert into questions(text, why, priority, created_at, expires_at) values (?,'',1,1,?)",
                    (a[0], time.time() + 9e5))
        con.close()
        out.append(True)
    elif step == "project":
        out.append(bool(projects.add_project(a[0], summary=a[1])))
    elif step == "day log":            # what the nightly run will read
        con = memory.today_open()
        out.append([list(r) for r in con.execute("select kind, text, meta from events order by at, id")])
        con.close()
    elif step == "screen":
        out.append([m["text"] for m in http("screens/memory/items")["memories"]])
server.should_exit = True
print("OUT " + json.dumps(out))
'''


class Life:
    def __init__(self, adaptive):
        self.dir = tempfile.mkdtemp(prefix="rivia-life-")
        self.env = dict(os.environ, HOME=self.dir, RIVIA_DIR=self.dir, RIVIA_HOME=self.dir,
                        RIVIA_DOTDIR=os.path.join(self.dir, "dot"), RIVIA_DB=os.path.join(self.dir, "auth.db"),
                        RIVIA_ADMIN_TOKEN_PATH=os.path.join(self.dir, "dot", "admin"), RIVIA_JWT_KEY=secrets.token_hex(32),
                        RIVIA_GOOGLE_TOKEN_PATH=os.path.join(self.dir, "dot", "g.json"), RIVIA_SIGNIN_CHECK="0",
                        RIVIA_NRC_LEXICON=os.path.join(self.dir, "none"), RIVIA_BODY_COLLECTOR="0", RIVIA_DREAM="0",
                        RIVIA_ROUTINES="0", RIVIA_DRIFT_WEEKLY="0", RIVIA_TRUST_KILL="0")
        self.env.pop("GEMINI_API_KEY", None)
        os.makedirs(self.env["RIVIA_DOTDIR"], mode=0o700)
        self.first = [["switch", "l9", True], ["switch", "l9.adaptive", adaptive]]

    def sit(self, *steps):
        """One server process: do these steps, then stop it. Returns each step's outcome."""
        n, steps, self.first = len(self.first), [*self.first, *steps], []
        r = subprocess.run([sys.executable, "-c", SITTING, json.dumps(steps)], capture_output=True, text=True,
                           cwd=os.path.dirname(os.path.abspath(__file__)), env=self.env, timeout=180)
        out = [ln for ln in r.stdout.splitlines() if ln.startswith("OUT ")]
        assert r.returncode == 0 and out, (r.stdout[-500:], r.stderr[-2500:])
        return json.loads(out[0][4:])[n:]


def earlier(text):
    """The Earlier today part of a memory block: (head, lines)."""
    if "Earlier today (word for word):" not in text:
        return "", []
    part = text.split("Earlier today (word for word):", 1)[1].split("\n\n", 1)[0].strip("\n").split("\n")
    lines = [ln for ln in part if ln.startswith("- ") or ln == "(...)"]
    return "\n".join(ln for ln in part if ln not in lines), lines


# ---- 9. a line from another chat says so -----------------------------------------------------------------------

def re_time(line):
    return re.match(r"- \d{1,2}:\d\d [AP]M, in another chat, (?:he|you) said: ", line) is not None


NOTE = 'A line marked "in another chat" was not said in this chat.'
for adaptive in (False, True):
    life = Life(adaptive)
    life.sit(["he", "A", "My dog is called Biscuit."], ["she", "A", "Biscuit is a great name for a dog."],
             ["he", "B", "My favourite colour is teal."], ["she", "B", "Teal, a lovely colour."],
             ["he", None, "My bike is a Falcon."])
    # the tablet restarts here
    in_a, same_chat, no_chat, bike, before, private, after = life.sit(
        ["he", "A", "Did I tell you my favourite colour in this chat?"], ["he", "A", "What is my dog called?"],
        ["he", None, "And what is my favourite colour, by the way?"], ["he", "A", "Which bike do I have?"],
        ["day log"], ["private", "Did I tell you my favourite colour in this chat?"], ["day log"])
    head, lines = earlier(in_a)
    colour = [ln for ln in lines if "teal" in ln.lower()]
    ok(len(colour) == 2 and all(re_time(ln) for ln in colour) and any("he said: My favourite" in ln for ln in colour)
       and any("you said: Teal" in ln for ln in colour),
       "asked in A about what he said in B: still recalled, marked right after the time (adaptive %s): %r" % (adaptive, lines))
    ok(NOTE in head, "and the head says what the mark means")
    head, lines = earlier(same_chat)
    dog = [ln for ln in lines if "Biscuit" in ln]
    ok(dog and not any("another chat" in ln for ln in dog) and NOTE not in head,
       "a line from this very chat has no mark, and the head stays short (adaptive %s)" % adaptive)
    ok(any("teal" in ln.lower() for ln in earlier(no_chat)[1]) and "another chat" not in no_chat,
       "his chat isn't known: no mark (adaptive %s)" % adaptive)
    ok(any("Falcon" in ln and "another chat" not in ln for ln in earlier(bike)[1]),
       "a line whose chat isn't known: no mark (adaptive %s)" % adaptive)
    ok(private["private"] is True and private["memory"]["text"] == "This is a private chat: you have no memories here and "
       "nothing is saved." and after == before, "a private chat: nothing changes there (adaptive %s)" % adaptive)

# The mark never costs a phone its memory block: it stays within the limit, with the full head and the short one.
marked = [{"id": 1, "at": at(9, 0), "kind": "message", "text": "x" * 400, "elsewhere": True},
          {"id": 2, "at": at(9, 1), "kind": "tool", "text": "searched the web", "elsewhere": True}]
ok(mapp.earlier_today_lines(marked).split("\n")[1] == "- 9:01 AM, in another chat, you did: searched the web",
   "a tool line is marked the same way")
mcon = memory.memory_open()
mcon.execute("delete from questions")
mcon.commit()
mcon.close()
con = memory.today_open()
memory.add_event(con, "message", "The cello lesson moved to noon.", at=at(16, 0), message_id="z1", chat_id="chat-1")
memory.add_event(con, "message", "When is the cello lesson?", at=at(16, 5), message_id="z2", chat_id="chat-2")
con.commit()
con.close()
facts_units = mapp._units(mapp.self_facts())


def recalled_at(asked, quote, extra=""):
    """Every limit (past her self-facts) at which `quote` is recalled; checks each size on the way."""
    from adaptive import bridge
    real, sizes = bridge.context, set()
    bridge.context = lambda *a, **k: (extra, False)      # adaptive memory's own lines, when there are any
    try:
        for spare in range(0, 1500, 20):
            got = mapp.context_view(asked, now=at(18, 40), record=False, limit=facts_units + spare)["text"]
            assert mapp._units(got) <= facts_units + spare, (spare, mapp._units(got))
            assert (", in another chat, he said: " in got) == bool(re.search(
                r"was not said in this chat|means not said in this chat|Not from this chat", got)), got[-400:]
            if quote in got:
                sizes.add(spare)
    finally:
        bridge.context = real
    return sizes


con = memory.today_open()
memory.add_event(con, "message", "When is the cello lesson?", at=at(16, 7), message_id="z3", chat_id="chat-1")
for n, (hour, chat) in enumerate(((17, "chat-1"), (17, "chat-1"), (18, "chat-1"))):
    memory.add_event(con, "message", "Zebra fact number %d about stripes." % n, at=at(hour, n), message_id="s%d" % n, chat_id=chat)
memory.add_event(con, "message", "Tell me about zebra stripes", at=at(18, 30), message_id="z4", chat_id="chat-1")
memory.add_event(con, "message", "Tell me about zebra stripes", at=at(18, 31), message_id="z5", chat_id="chat-2")
con.commit()
con.close()
for beside in ("", "Personal context.\n- Keep it concise, answer first."):
    for same_chat, other_chat_, quote, what in (("z3", "z2", "The cello lesson moved", "one line"),
                                                ("z4", "z5", "Zebra fact number 0", "three lines")):
        here, there = recalled_at(same_chat, quote, beside), recalled_at(other_chat_, quote, beside)
        ok(here and here <= there, "%s from another chat: recalled at every size where the same words from this chat are, "
           "always with the explanation%s" % (what, " (beside adaptive guidance)" if beside else ""))
print("T243 (9) lines from another chat are marked (%d checks)" % COUNT["n"])

# ---- 10. "forget" counts from the very next reply ----------------------------------------------------------------
# What he asks her to forget, in his words -> (the words a line may not carry | "bare" for the message before | None).
for said, want in (
        ("forget about Blue Wren Cafe", {"wren", "cafe"}),
        ("Rivia, please forget what I said about moving the dentist appointment.", {"moving", "dentist", "appointment"}),
        ("Forget that I told you about Sarah’s party!", {"sarah", "party"}),
        ("ok forget about dinner, let's do sushi instead", {"dinner"}),
        ("forget about the canoe, the kayak and the tent", {"canoe", "kayak", "tent"}),
        ("Can you forget everything I said about St. Mary's?", {"mary"}),
        ("forget about Kim", {"kim"}),
        ("forget the blue car", {"car"}),
        ("forget about tomorrow", {"tomorrow"}),
        ("It rained. Never mind, forget about the umbrella.", {"umbrella"}),
        ("forget that", "bare"), ("Forget it.", "bare"), ("never mind, forget it", "bare"), ("forget about it", "bare"),
        ("forget what I just said", "bare"), ("Forget that. What's the weather in Oslo?", "bare"),
        ("Forget that, what's the weather in Oslo?", "bare"),
        ("don't forget about the dentist", None), ("I forgot about Blue Wren Cafe", None), ("Never forget that day", None),
        ("did you forget about dinner?", None), ("I always forget about lunch", None), ("unforgettable cafe", None)):
    order, words = memory.memory_order(said)
    got = None if order != "forget" else {w for w in words} or "bare"
    ok(got == (want if want in (None, "bare") else {memory._root(w) for w in want}), "%r -> %r" % (said, got))
for said, want in (("Remember that I park on level three", True), ("please remember the umbrella", True),
                   ("Don't forget about the dentist", True), ("Can you remember that I like tea?", True),
                   ("Remember when we went to the lake?", False), ("Do you remember the lake?", False),
                   ("I can't remember the lake", False), ("I remember the lake", False)):
    ok((memory.memory_order(said)[0] == "remember") is want, "remember order %s: %r" % (want, said))
ok(all(memory._root(a) == memory._root(b) for a, b in (("cafes", "cafe"), ("parties", "party"), ("moved", "moving"),
                                                       ("speeds", "speed"), ("glasses", "glass"))), "one word in its forms")


def none_of(text, *words):
    return not any(w.lower() in text.lower() for w in words)


for adaptive in (False, True):
    how = " (adaptive %s)" % adaptive
    life = Life(adaptive)
    told = life.sit(
        ["memory", "event", "He wants to try Blue Wren Cafe.", "blue wren cafe"],
        ["memory", "fact", "He owns a blue jacket.", "clothes"],
        ["question", "How was the Blue Wren Caf\u00e9?"], ["project", "Wren evening", "Dinner with friends"],
        ["he", "A", "Dinner on Friday is at Blue Wren Cafe."], ["she", "A", "Friday dinner at Blue Wren Cafe, noted."],
        ["he", "A", "I bought a blue jacket for dinner on Friday."], ["she", "A", "The blue jacket suits a Friday dinner."],
        ["he", "A", "Where is dinner on Friday?"],
        ["he", "B", "forget about Blue Wren Cafe"], ["she", "B", "Done, Blue Wren Cafe is forgotten."],
        # and a bare "forget that", in the middle of talk about the same thing elsewhere
        ["he", "B", "The choir sings on Sunday."], ["he", "A", "I'm thinking of leaving the choir."],
        ["she", "A", "Leaving the choir is a big step."], ["he", "B", "The choir needs a new pianist."],
        ["he", "A", "Forget that."], ["she", "A", "Okay, no more about leaving the choir."], ["day log"])
    ok("Blue Wren Cafe" in told[8] and "Wren evening" in told[8], "before: she knows about it" + how)
    ok(none_of(told[9], "wren", "caf"), "from the reply to the forget itself on: nothing of it" + how)
    # the tablet restarts here
    dinner, cafe, jacket, _, mention, choir, choir_b, log, private, _, back, again, later, screen = life.sit(
        ["he", "A", "Where is dinner on Friday?"], ["he", "B", "What was that cafe called?"],
        ["he", "A", "What did I buy for dinner on Friday?"],
        ["he", "A", "They say Blue Wren Cafe has good soup."], ["he", "B", "Who has good soup?"],
        ["he", "A", "What did I say about leaving the choir?"], ["he", "B", "What about the choir on Sunday?"],
        ["day log"], ["private", "Where is dinner on Friday?"],
        ["he", "B", "Remember I do want dinner at Blue Wren Cafe on Friday."], ["he", "A", "Where is dinner on Friday?"],
        ["he", "B", "Forget about Blue Wren Cafe."], ["he", "A", "Where is dinner on Friday?"], ["screen"])
    ok(none_of(dinner, "wren", "caf") and none_of(cafe, "wren", "is forgotten", "forget about"),
       "after a restart, in both chats: not in today's lines, a memory, her question or a project" + how)
    ok("blue jacket for dinner" in jacket and "owns a blue jacket" in jacket, "what only shares an everyday word stays" + how)
    ok(none_of(mention, "good soup."), "a passing mention doesn't bring it back" + how)
    ok(all(none_of(g, "thinking of leaving", "big step", "no more about") for g in (choir, choir_b)),
       "forget that: the message before it and her replies around it are left out" + how)
    ok("sings on Sunday" in choir_b and "needs a new pianist" in choir + choir_b, "only those: the rest of the choir stays" + how)
    ok(log[:len(told[-1])] == told[-1] and [json.loads(r[2]).get("order") for r in log
       if r[1] == "forget about Blue Wren Cafe"] == ["forget"], "nothing is deleted: the nightly run reads the whole day" + how)
    ok(private["memory"]["text"].startswith("This is a private chat") and private["style"] == "",
       "a private chat: nothing changes there" + how)
    ok("Dinner on Friday is at Blue Wren Cafe." in back and "He wants to try Blue Wren Cafe." in back
       and "Wren evening" in back and none_of(back, "forget about", "is forgotten"), "his later remember brings it back" + how)
    ok(none_of(again + later, "wren", "caf") and "He wants to try Blue Wren Cafe." in screen,
       "a later forget counts again; the memory page still has it" + how)

# With adaptive memory on, what he had asked it to keep is covered the same way while she reads it.
got = Life(True).sit(
    ["he", "A", "Please remember that Oakdale works for dinner."], ["he", "A", "Remember for project pottery: kiln is at Oakdale"],
    ["he", "A", "Checkpoint for pottery: bowl thrown | glaze it at Oakdale"],
    ["he", "A", "Open question for pottery: Is Oakdale open on Sunday?"],
    ["he", "B", "How is the pottery going?"], ["he", "B", "What works for dinner?"], ["he", "B", "forget about Oakdale"],
    ["he", "A", "How is the pottery going?"], ["he", "A", "What works for dinner?"],
    ["he", "A", "Please remember that Oakdale suits dinner."], ["he", "B", "What works for dinner?"])
ok("Oakdale" in got[4] and "Oakdale" in got[5] and none_of(got[7] + got[8], "oakdale"),
   "adaptive memory: a fact, a note, a checkpoint and an open question that carry it are left out")
ok("Oakdale suits dinner" in got[10] and none_of(got[10], "works for dinner:", "Oakdale works"),
   "what he asks it to keep after that is used, the older note stays out")
print("T243 (10) forget counts right away (%d checks)" % COUNT["n"])
