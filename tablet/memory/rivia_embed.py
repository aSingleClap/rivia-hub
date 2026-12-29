# rivia_embed.py: memory search by meaning, on the tablet (Jordan, Dec 4: "Set it up now so it's ready make sure it's
# one of the fast smaller models not the 3b").
#
# Model: bge-small-en-v1.5 (33M parameters, Q8_0, 36 MB, 384 numbers per text), run by llama.cpp's llama-embedding.
# Not one of the chat models (the 1.5B/3B Qwen and Hermes): an embedding model only turns text into numbers so that
# texts that mean the same thing land close together. "my sister" finds "His sister Maya started nursing school"
# without sharing a word (checked Dec 4: 0.64 vs 0.51 for an unrelated memory). About 1.3 s a call on the tablet,
# almost all of it loading the model; nothing leaves the tablet.
#
#   - Memories are indexed when saved (the dream, an edit on the memory screen): memory.db memory_vectors.
#   - Recall (M5) embeds his message once and adds the closest memories to the word-matched ones.
#   - Switch 9.5 (l9.meaning). Model missing, too slow (4 s) or any error: recall just uses word matching.
# Text handed to the model goes through a private temp file in ~/rivia/tmp (0600), deleted right after.
import array
import asyncio
from contextlib import closing
import hashlib
import json
import math
import os
import subprocess
import sys
import tempfile
import threading
import time

import rivia_embed_worker as worker
import rivia_perf as perf

MODEL_PATH = os.path.expanduser(os.environ.get("RIVIA_EMBED_MODEL", "~/models/embed/bge-small-en-v1.5-q8_0.gguf"))
BIN = os.environ.get("RIVIA_EMBED_BIN", "/data/data/com.termux/files/usr/bin/llama-embedding")
MODEL_NAME = "bge-small-en-v1.5-q8_0"
DIM = 384
TIMEOUT_S = 4.0
THREADS = 2
QUERY_PREFIX = "Represent this sentence for searching relevant passages: "   # bge's own query instruction
MIN_SCORE = 0.50           # Dec 4 calibration on the tablet: real matches 0.51-0.60; unrelated lines up to 0.46 (short memories
                          # score high on everything). A wrong memory is worse than a missed one; word matching still runs.
BATCH = 32
TEXT_MAX = 1000
# Do not let a very long query monopolize the only slot after its deadline.
# Word matching still sees the full request. Limit by bytes for dense Unicode.
QUERY_BYTES = 192
_indexing = threading.Lock()

SCHEMA = """
create table if not exists memory_vectors(
  memory_id integer primary key,
  text_hash text not null,
  model text not null,
  vec blob not null
);
create trigger if not exists memory_vectors_edit after update of text,status on memories
when old.text != new.text or new.status != 'active' begin
  delete from memory_vectors where memory_id=old.id;
end;
create trigger if not exists memory_vectors_delete after delete on memories begin
  delete from memory_vectors where memory_id=old.id;
end;
create trigger if not exists memory_vectors_insert after insert on memories begin
  delete from memory_vectors where memory_id=new.id;
end;
"""


def _log(msg):
    print("rivia embed: %s" % msg, file=sys.stderr)


def available():
    """True when the switch is on and the model and the tool are both there."""
    try:
        import rivia_toggles as toggles
        if not toggles.runs("l9.meaning"):
            return False
    except Exception:  # noqa: BLE001
        return False
    return os.path.isfile(MODEL_PATH) and (os.access(BIN, os.X_OK) or
                                            (perf.enabled() and os.access(worker.SERVER, os.X_OK)))


def worker_available():
    return os.access(worker.SERVER, os.X_OK) and available()


def _hash(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def embed(texts, runner=None, *, query=False):
    """Unit-length vectors for texts (one per text), or None on any problem. runner (tests) replaces the call."""
    texts = [" ".join((t or "").split())[:TEXT_MAX] or "." for t in texts]
    if not texts:
        return []
    if runner is not None:
        return runner(texts)
    if perf.fast() and not query:
        # No caller can start indexing from the typed context request.
        return None
    if perf.enabled() and (worker.managed() or perf.fast()):
        if query:
            if _indexing.locked():
                perf.fallback("busy")
                return None
            if worker.ready() or perf.fast() or os.access(worker.SERVER, os.X_OK):
                budget = perf.semantic_timeout()
                if budget <= 0:
                    perf.fallback("timeout")
                    return None
                inputs = [t.encode("utf-8")[:QUERY_BYTES].decode("utf-8", "ignore") for t in texts]
                return worker.encode(inputs, DIM, timeout=budget)
            # The legacy path can still use the CLI on a CLI-only device.
        elif worker.ready():
            # A timeout has already spent the budget. Never start a second
            # inference for the same batch. The repair scan can retry later.
            # Bound each worker job even for an unbounded import or a large
            # rule list. Do not leave a 32-item job running past its timeout.
            deadline = time.monotonic() + TIMEOUT_S
            vectors = []
            for start in range(0, len(texts), 4):
                with _indexing:
                    left = deadline - time.monotonic()
                    if left <= 0 or (start and left < 1.5):
                        return None
                    part = worker.encode(texts[start:start + 4], DIM, timeout=left)
                if part is None:
                    return None
                vectors.extend(part)
            return vectors
        elif os.access(worker.SERVER, os.X_OK) and not os.access(BIN, os.X_OK):
            return None
    if not os.access(BIN, os.X_OK):
        return None
    import rivia_store as store
    folder = os.path.join(store.rivia_dir(), "tmp")
    os.makedirs(folder, mode=0o700, exist_ok=True)
    fd, path = tempfile.mkstemp(dir=folder, prefix="embed-", suffix=".txt")
    try:
        os.chmod(path, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("\n".join(texts))
        env = dict(os.environ)
        pre = "/data/data/com.termux/files/usr/lib/libtermux-exec-ld-preload.so"
        if os.path.exists(pre):
            env.setdefault("LD_PRELOAD", pre)
        out = subprocess.run([BIN, "-m", MODEL_PATH, "-f", path, "--embd-separator", "\n",
                              "--embd-output-format", "json", "--embd-normalize", "2", "--pooling", "cls",
                              "-t", str(THREADS)], capture_output=True, timeout=TIMEOUT_S, env=env)
        if out.returncode != 0:
            _log("the model exited with %d" % out.returncode)
            return None
        data = json.loads(out.stdout.decode("utf-8", "replace"))["data"]
        vecs = [d["embedding"] for d in sorted(data, key=lambda d: d["index"])]
        if len(vecs) != len(texts) or any(len(v) != DIM for v in vecs):
            _log("unexpected output shape")
            return None
        return vecs
    except subprocess.TimeoutExpired:
        _log("too slow (over %.0f s)" % TIMEOUT_S)
        return None
    except Exception as e:  # noqa: BLE001
        _log("skipped (%s)" % type(e).__name__)
        return None
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


def _pack(v):
    return array.array("f", v).tobytes()


def _unpack(b):
    a = array.array("f")
    a.frombytes(b)
    return a


def index(con, runner=None, limit=None):
    """Embeds active memories whose text has no current vector. Returns how many were indexed (0 on any problem)."""
    if runner is None and not available():
        return 0
    con.executescript(SCHEMA)
    return _write_vectors(con, _pending(con, None, limit), runner)


def _pending(con, cursor, limit):
    todo = []
    rows = con.execute("select m.id, m.text, v.text_hash from memories m left join memory_vectors v "
                       "on v.memory_id=m.id and v.model=? where m.status='active' "
                       "and (? is null or m.id>?) order by m.id", (MODEL_NAME, cursor, cursor))
    for mid, text, digest in rows:
        if limit is not None and len(todo) >= limit:
            break
        if digest != _hash(text):
            todo.append((mid, text))
    return todo


def _write_vectors(con, todo, runner=None):
    n = 0
    size = 4 if worker.ready() else BATCH
    for i in range(0, len(todo), size):
        chunk = todo[i:i + size]
        vecs = embed([t for _, t in chunk], runner=runner)
        if vecs is None:
            break
        # Changes can commit while the model is running. Re-check inside the
        # write statement so an old job cannot resurrect or overwrite a vector.
        for (mid, text), v in zip(chunk, vecs):
            saved = con.execute(
                "insert or replace into memory_vectors(memory_id,text_hash,model,vec) "
                "select id,?,?,? from memories where id=? and status='active' and text=?",
                (_hash(text), MODEL_NAME, _pack(v), mid, text))
            n += saved.rowcount
    return n


def search(con, query, limit=5, runner=None, min_score=MIN_SCORE):
    """Active memories closest in meaning to query: [{"id", "text", "score"}], best first. [] on any problem."""
    if not (query or "").strip() or (runner is None and not available()):
        return []
    try:
        con.executescript(SCHEMA)
        if not con.execute("select 1 from memory_vectors where model=? limit 1", (MODEL_NAME,)).fetchone():
            return []
        q = embed([QUERY_PREFIX + query], runner=runner, query=True)
        if not q:
            return []
        qv = q[0]
        rows = con.execute("select m.id, m.text, v.vec, v.text_hash, m.about from memories m join memory_vectors v on v.memory_id = m.id "
                           "where m.status = 'active' and v.model = ?", (MODEL_NAME,)).fetchall()
        scored = []
        for mid, text, blob, digest, about in rows:
            if digest != _hash(text):
                continue
            v = _unpack(blob)
            s = sum(a * b for a, b in zip(qv, v))
            if s >= min_score and not math.isnan(s):
                scored.append({"id": mid, "text": text, "about": about, "score": round(s, 3)})
        scored.sort(key=lambda r: -r["score"])
        return scored[:limit]
    except Exception as e:  # noqa: BLE001
        _log("search skipped (%s)" % type(e).__name__)
        return []


# The DB itself is the work queue: active rows without a current vector.
# A wake only speeds up a rescan, so a shutdown cannot lose a committed edit.
_index_wake = None


def background_indexing():
    return perf.enabled() and _index_wake is not None


def request_index():
    wake = _index_wake
    if not perf.enabled() or wake is None:
        return False
    loop, event = wake
    try:
        loop.call_soon_threadsafe(event.set)
        return True
    except RuntimeError:  # loop already closed
        return False


def _index_batch(cursor):
    import rivia_memory as memory
    if not perf.enabled() or not available():
        return None
    with closing(memory.memory_open()) as con:
        if cursor is None:
            # Sweep orphan vectors left by older versions before triggers existed.
            con.execute("delete from memory_vectors where not exists (select 1 from memories m "
                        "where m.id=memory_vectors.memory_id and m.status='active')")
        todo = _pending(con, cursor, 4)
        _write_vectors(con, todo)
        # Advance by attempted IDs, including rows deleted mid-batch. A failed
        # row retries on the next scan without starving the rest of the queue.
        return todo[-1][0] if len(todo) == 4 else None


async def index_loop():
    global _index_wake
    event = asyncio.Event()
    _index_wake = (asyncio.get_running_loop(), event)
    event.set()
    try:
        while True:
            try:
                await asyncio.wait_for(event.wait(), timeout=60)
            except asyncio.TimeoutError:
                pass
            event.clear()
            if not perf.enabled():
                continue
            try:
                cursor = None
                while True:
                    cursor = await asyncio.to_thread(_index_batch, cursor)
                    if cursor is None:
                        break
                    await asyncio.sleep(0.1)
            except Exception as exc:
                _log("background index deferred (%s)" % type(exc).__name__)
    finally:
        _index_wake = None
