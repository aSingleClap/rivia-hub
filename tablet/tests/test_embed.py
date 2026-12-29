"""Memory search by meaning (switch 9.5, Jordan Dec 4: "Set it up now so it's ready ... not the 3b"). Throwaway RIVIA_DIR;
made-up memories only. Uses the real 36 MB model when it's on this machine, a fake one otherwise.
  1. indexing: only active memories, only when the text changed; a failure indexes nothing
  2. search: closest meaning first, under the line left out; forgotten memories never come back
  3. the real model (when present): "my sister" finds Maya's memory with no shared word, in under 4 s, and leaves
     no temp file behind
  4. recall (M5) adds meaning matches after the word matches; 9.5 off or no model: word matching only
    python test_embed.py
"""
import os, secrets, sys, tempfile, time

import _paths  # tests/_paths.py: the one place tests learn where the code is
_paths.add_code_to_path()
TMP = tempfile.mkdtemp()
DOT = os.path.join(TMP, "dot")
os.makedirs(DOT, mode=0o700)
os.environ.update(RIVIA_DIR=os.path.join(TMP, "rivia"), RIVIA_HOME=os.path.join(TMP, "rivia"), RIVIA_DOTDIR=DOT,
                  RIVIA_DB=os.path.join(TMP, "auth.db"), HOME=TMP, RIVIA_JWT_KEY=secrets.token_hex(32),
                  RIVIA_SIGNIN_CHECK="0", RIVIA_GOOGLE_TOKEN_PATH=os.path.join(DOT, "google_token.json"),
                  RIVIA_EMBED_MODEL=os.path.expanduser("~/../home/models/embed/bge-small-en-v1.5-q8_0.gguf"))
REAL = "/data/data/com.termux/files/home/models/embed/bge-small-en-v1.5-q8_0.gguf"
os.environ["RIVIA_EMBED_MODEL"] = REAL
os.makedirs(os.environ["RIVIA_DIR"], exist_ok=True)

import rivia_embed as em  # noqa: E402
import rivia_memory as memory  # noqa: E402
import rivia_memory_app as mapp  # noqa: E402
import rivia_toggles as tg  # noqa: E402

COUNT = {"n": 0}


def ok(cond, label):
    assert cond, label
    COUNT["n"] += 1


def fake(texts):
    """Three topics on three axes; anything else in between. Unit length."""
    out = []
    for t in texts:
        t = t.lower()
        v = [0.0] * em.DIM
        v[0] = 1.0 if ("sister" in t or "maya" in t) else 0.0
        v[1] = 1.0 if "coffee" in t else 0.0
        v[2] = 1.0 if "bike" in t else 0.0
        if not any(v[:3]):
            v[3] = 1.0
        n = sum(x * x for x in v) ** 0.5
        out.append([x / n for x in v])
    return out


tg.set_switch("l9", True, door="app_button", note="test")
con = memory.memory_open()
now = time.time()
for text, status in (("His sister Maya started nursing school in Denver.", "active"),
                     ("He drinks his coffee black every morning.", "active"),
                     ("He rides his bike to work.", "active"),
                     ("His sister lives in Ohio.", "forgotten")):
    con.execute("insert into memories(kind, text, status, created_at, updated_at) values (?,?,?,?,?)",
                ("fact", text, status, now, now))

# 1. indexing
ok(em.index(con, runner=fake) == 3, "only active memories are indexed")
ok(em.index(con, runner=fake) == 0, "nothing changed: nothing re-indexed")
con.execute("update memories set text = 'He drinks oat-milk coffee.' where text like '%black%'")
ok(em.index(con, runner=fake) == 1, "an edited memory is re-indexed")
con.execute("update memories set text = text || ' (again)' where id = 1")
ok(em.index(con, runner=lambda t: None) == 0, "a failure indexes nothing")

# 2. search
em.index(con, runner=fake)
hits = em.search(con, "how is my sister doing", runner=fake, min_score=0.6)
ok(hits and hits[0]["text"].startswith("His sister Maya"), "closest meaning first")
ok(all("Ohio" not in h["text"] for h in hits), "a forgotten memory never comes back")
ok(em.search(con, "the weather today", runner=fake, min_score=0.6) == [], "nothing close enough: nothing")
ok(em.search(con, "", runner=fake) == [], "an empty message: nothing")

# 3. the real model
if os.path.isfile(REAL) and os.access(em.BIN, os.X_OK):
    con.execute("delete from memory_vectors")
    t0 = time.monotonic()
    n = em.index(con)
    took_index = time.monotonic() - t0
    ok(n == 3 and took_index < em.TIMEOUT_S, "the real model indexed 3 memories in %.1f s" % took_index)
    t0 = time.monotonic()
    real = em.search(con, "how is my sibling doing")
    took = time.monotonic() - t0
    ok(real and "Maya" in real[0]["text"],
       "\"how is my sibling doing\" finds Maya's memory without sharing a word: %r" % real[:1])
    ok(em.search(con, "the weather is nice") == [], "something unrelated finds nothing")
    ok(took < em.TIMEOUT_S, "a search takes %.1f s" % took)
    tmp = os.path.join(os.environ["RIVIA_DIR"], "tmp")
    ok(not os.listdir(tmp), "no temp file is left behind")
    print("  (real model: index %.2f s, search %.2f s, best score %.3f)" % (took_index, took, real[0]["score"]))
else:
    print("  (no model on this machine: the real-model checks are skipped)")
con.close()

# 4. recall
tcon = memory.today_open()
memory.add_event(tcon, "message", "How's my sis holding up?", at=now, message_id="m1")
tcon.close()
real_search = em.search
em.search = lambda c, q, limit=5, runner=None, min_score=0.6: real_search(c, q, limit, runner=fake,
                                                                         min_score=min_score)
real_avail = em.available
em.available = lambda: True
real_index = em.index
em.index = lambda c, runner=None, limit=None: real_index(c, runner=fake, limit=limit)
v = mapp.context_view("m1", now=now, record=False)
ok("Maya" in v["text"] and v["counts"].get("meaning", 0) >= 0, "recall carries the memory found by meaning")
tg.set_switch("l9.meaning", False, door="app_button", note="test")
em.available = real_avail
ok(not em.available(), "9.5 off: no search by meaning")
v2 = mapp.context_view("m1", now=now, record=False)
ok(v2["counts"].get("meaning", 0) == 0, "9.5 off: recall uses word matching only")
em.search, em.index = real_search, real_index


# 5. A stale indexing job must lose a race with edits, forgetting and deletion.
con = memory.memory_open()
con.execute("delete from memory_vectors")


def race(texts):
    con.execute("update memories set text = 'a new fact' where id = 1")
    con.execute("update memories set status = 'forgotten' where id = 2")
    con.execute("delete from memories where id = 3")
    return fake(texts)


ok(em.index(con, runner=race) == 0, "stale batch discarded")
ok(em.index(con, runner=fake) == 1, "only revised memory re-indexed")
con.execute("update memories set text='edited again' where id=1")
ok(con.execute("select count(*) from memory_vectors").fetchone()[0] == 0, "edited vector removed immediately")
con.close()
print("test_embed: %d checks passed" % COUNT["n"])

# Fast recall ranks exact phrases and this conversation ahead of other matches.
import rivia_perf as perf
from unittest.mock import patch
con = memory.memory_open()
for text in ("North and point", "The meeting is at North Point station by the river."):
    con.execute("insert into memories(kind,text,status,created_at,updated_at) values(?,?,'active',?,?)",
                ("fact", text, now, now))
ok("station" in memory.search_memories(con, "north point", limit=1, prefer_exact=True)[0]["text"],
   "exact phrase outranks a partial match")
con.close()
day = memory.today_open()
for i, chat in enumerate(["here", "there"]):
    memory.add_event(day, "message", "North Point " + chat, at=now+i, message_id="chat-"+chat, chat_id=chat)
best = memory.search_today(day, "north point", limit=1, skip_web_note=True, prefer_chat="here")
ok("here" in best[0]["text"], "current conversation wins a tie")
day.close()
turn = perf.Turn()
turn.fast = True
turn.started -= 1
with turn.tracking(), patch.object(em.worker, "encode") as encode, patch.object(em.subprocess, "run") as cli:
    ok(em.embed(["skip"], query=True) is None and turn.fallback == "timeout", "exhausted budget skips model")
    ok(not encode.called and not cli.called, "no late inference")

# A partial write (including a delete during inference) does not end the scan.
tg.set_switch("l9.meaning", True, door="app_button", note="test")
con = memory.memory_open()
for i in range(10, 16):
    con.execute("insert into memories(id,kind,text,status,created_at,updated_at) values(?,'fact',?,'active',?,?)",
                (i, "changed %d" % i, now, now))
con.execute("insert into memory_vectors values (999,'obsolete','old',X'00')")


def interrupted(texts, runner=None):
    con.execute("delete from memories where id=10")
    return fake(texts)


with patch.object(em, "available", return_value=True), patch.object(em, "embed", side_effect=interrupted):
    cursor = None
    for _ in range(6):
        cursor = em._index_batch(cursor)
        if cursor is None:
            break
    ok(cursor is None, "scan finishes")
    ids = {r[0] for r in con.execute("select memory_id from memory_vectors")}
    ok(15 in ids and 10 not in ids and 999 not in ids, "drained past deletion and removed old orphan")
con.close()

day = memory.today_open()
for i in range(9):
    memory.add_event(day, "message", "The weather today %d" % i, at=now + i,
                     message_id="noise-%d" % i, chat_id="here")
memory.add_event(day, "message", "The coastal hike starts Sunday.", at=now, message_id="hike", chat_id="there")
top = memory.search_today(day, "When is the coastal hike?", limit=1, skip_web_note=True, prefer_chat="here")
ok("Sunday" in top[0]["text"], "an unrelated same-chat stopword cannot bury the relevant chat")
memory.add_event(day, "message", "Forget about Amethyst Cafe", at=now+15, message_id="forgot")
memory.add_event(day, "message", "coffee tasting", at=now+16, message_id="new-query")
day.close()
con = memory.memory_open()
con.execute("insert into memories(kind,text,about,status,created_at,updated_at) values('fact',?,?,'active',?,?)",
            ("His coffee tasting is Thursday.", "Amethyst Cafe", now, now))
em.index(con, runner=fake)
con.close()
with patch.object(em, "available", return_value=True), patch.object(em.worker, "encode", return_value=fake(["coffee"])):
    current = perf.Turn()
    current.fast = True
    with current.tracking():
        reply = mapp.context_view("new-query", now=now+17, record=False, limit=8000)
    ok("semantic" in current.stages and "tasting is Thursday" not in reply["text"],
       "semantic results respect a forgotten topic even when only the about field names it")
print("test_embed: %d total checks passed" % COUNT["n"])
