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
import hashlib
import json
import math
import os
import subprocess
import sys
import tempfile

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

SCHEMA = """
create table if not exists memory_vectors(
  memory_id integer primary key,
  text_hash text not null,
  model text not null,
  vec blob not null
);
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
    return os.path.isfile(MODEL_PATH) and os.access(BIN, os.X_OK)


def _hash(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def embed(texts, runner=None):
    """Unit-length vectors for texts (one per text), or None on any problem. runner (tests) replaces the call."""
    texts = [" ".join((t or "").split())[:TEXT_MAX] or "." for t in texts]
    if not texts:
        return []
    if runner is not None:
        return runner(texts)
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
    have = {r[0]: r[1] for r in con.execute("select memory_id, text_hash from memory_vectors where model = ?",
                                            (MODEL_NAME,))}
    todo = [(mid, text) for mid, text in con.execute("select id, text from memories where status = 'active'")
            if have.get(mid) != _hash(text)]
    if limit is not None:
        todo = todo[:limit]
    n = 0
    for i in range(0, len(todo), BATCH):
        chunk = todo[i:i + BATCH]
        vecs = embed([t for _, t in chunk], runner=runner)
        if vecs is None:
            break
        con.executemany("insert or replace into memory_vectors values (?,?,?,?)",
                        [(mid, _hash(text), MODEL_NAME, _pack(v)) for (mid, text), v in zip(chunk, vecs)])
        n += len(chunk)
    return n


def search(con, query, limit=5, runner=None, min_score=MIN_SCORE):
    """Active memories closest in meaning to query: [{"id", "text", "score"}], best first. [] on any problem."""
    if not (query or "").strip() or (runner is None and not available()):
        return []
    try:
        con.executescript(SCHEMA)
        rows = con.execute("select m.id, m.text, v.vec from memories m join memory_vectors v on v.memory_id = m.id "
                           "where m.status = 'active' and v.model = ?", (MODEL_NAME,)).fetchall()
        if not rows:
            return []
        q = embed([QUERY_PREFIX + query], runner=runner)
        if not q:
            return []
        qv = q[0]
        scored = []
        for mid, text, blob in rows:
            v = _unpack(blob)
            s = sum(a * b for a, b in zip(qv, v))
            if s >= min_score and not math.isnan(s):
                scored.append({"id": mid, "text": text, "score": round(s, 3)})
        scored.sort(key=lambda r: -r["score"])
        return scored[:limit]
    except Exception as e:  # noqa: BLE001
        _log("search skipped (%s)" % type(e).__name__)
        return []
