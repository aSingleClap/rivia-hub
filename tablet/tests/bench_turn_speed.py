"""100 synthetic turns over loopback. Run from tablet with python3 tests/bench_turn_speed.py."""
import asyncio
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import os
import secrets
import socket
import statistics
import tempfile
import threading
import time
import urllib.request

import _paths
_paths.add_code_to_path()
model = os.path.expanduser("~/models/embed/bge-small-en-v1.5-q8_0.gguf")
tmp = tempfile.TemporaryDirectory()
root = tmp.name
for key in list(os.environ):
    if key.startswith("RIVIA_") or key in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_APPLICATION_CREDENTIALS"):
        del os.environ[key]
os.environ.update(HOME=root, RIVIA_HOME=root, RIVIA_DIR=root, RIVIA_DOTDIR=root,
                  RIVIA_DB=root + "/auth.db", RIVIA_ADMIN_TOKEN_PATH=root + "/admin.token",
                  RIVIA_EMBED_MODEL=model, RIVIA_JWT_KEY=secrets.token_hex(32),
                  RIVIA_GOOGLE_TOKEN_PATH=root + "/absent", RIVIA_SIGNIN_CHECK="0",
                  RIVIA_BODY_COLLECTOR="0", RIVIA_DREAM="0", RIVIA_DRIFT_WEEKLY="0",
                  RIVIA_ROUTINES="0", RIVIA_HISTORY="0", RIVIA_FAST_CONTEXT="1")

import uvicorn
import rivia_auth as auth
import rivia_embed as embed
import rivia_line_wait as line_wait
import rivia_memory as memory
import rivia_reading_flash as flash
import rivia_server as server
import rivia_toggles as toggles

reads = Counter()


def local_read(message_id, text, **kwargs):
    reads[message_id] += 1
    if message_id.startswith("slow"):
        time.sleep(2)
    if message_id.startswith("absent"):
        raise RuntimeError("synthetic offline")
    return "ok"


def call(suffix, body=None):
    req = urllib.request.Request(base + suffix, data=json.dumps(body).encode() if body else None,
                                 headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as response:
        data = json.load(response)
        assert response.status == 200 and data["ok"], response.status
        return response.headers, data


def turn(i, text, mode="normal", status=None):
    mid = mode + "-" + str(i)
    started = time.monotonic()
    headers, _ = call("words", {"message_id": mid, "text": text, "chat_id": "sample-%d" % (i % 3),
                                "sent_at": int(time.time() * 1000)})
    route = "context?after=%s&mem_max=8000&fast=1&timing=1" % mid
    if mode == "plugin":
        route += "&use=unknown-example"
    _, out = call(route)
    elapsed = (time.monotonic() - started) * 1000
    assert out["timing"]["outcome"] == "ok" and out["memory"]["ok"]
    if status:
        assert headers.get("X-Rivia-Memory-Command") == "1"
        assert out["memory"]["adaptive_result"]["status"] == status
    if mode == "plugin":
        assert not out["plugin"]["ok"]
    if mode == "slow":
        assert "one practical step" in out["style"] and not line_wait.is_done(mid)
    if mode == "corrected":
        assert "User stated (favorite game): go" in out["memory"]["text"]
    if mode == "forgotten":
        assert "User stated (favorite game)" not in out["memory"]["text"]
    return mode, out["timing"], elapsed


def stats(samples):
    samples = sorted(samples)
    return [round(n, 2) for n in (min(samples), statistics.median(samples),
                                 samples[(len(samples)*95-1)//100], max(samples))]


def bench():
    start = time.monotonic()
    while not daemon.started:
        assert thread.is_alive() and time.monotonic() - start < 30
        time.sleep(0.05)
    if embed.worker_available():
        while not embed.worker.ready():
            assert time.monotonic() - start < 30
            time.sleep(0.05)
        with closing(memory.memory_open()) as db:
            while not db.execute("select count(*) from memory_vectors").fetchone()[0]:
                assert time.monotonic() - start < 30
                time.sleep(0.05)
    print("Local worker ready", embed.worker.ready(), flush=True)
    results = [
        turn(0, "Remember that my favorite game is chess.", "write", "saved"),
        turn(1, "Actually, my favorite game is go.", "write", "corrected"),
        turn(2, "What is my favorite game?", "corrected"),
        turn(3, "Forget my favorite game.", "write", "forgotten"),
        turn(4, "What is my favorite game?", "forgotten"),
    ]
    for i in range(5, 90):
        mode = "slow" if i < 10 else "absent" if i < 15 else "plugin" if i < 20 else "normal"
        text = "I'm overwhelmed" if mode == "slow" else ("Any news about my sibling?", "What about the bike?",
                "Help plan a weekend walk", "Tell me about the lake")[i % 4]
        results.append(turn(i, text, mode))
    with ThreadPoolExecutor(max_workers=2) as pool:
        results.extend(pool.map(lambda i: turn(i, "Which trail for our walk?", "pair"), range(90, 100)))
    _, private = call("context?after=hidden&fast=1&timing=1&private=1")
    assert private["private"] and "timing" not in private
    assert len(results) == 100
    for i in range(5, 15):
        mid = ("slow" if i < 10 else "absent") + "-" + str(i)
        assert asyncio.run(line_wait.wait_for(mid))[0] == "done" and reads[mid] == 1
    print("ms [min, median, p95, max], fallback counts")
    for mode in ("all", "normal", "slow", "absent", "plugin", "pair", "write"):
        group = [r for r in results if r[0] == mode or mode == "all"]
        print(mode, len(group), "context", stats([r[1]["ms"]["total"] for r in group]),
              "words + context", stats([r[2] for r in group]), dict(Counter(r[1]["fallback"] for r in group)))
    for stage in ("memory", "semantic", "adaptive", "line", "talk", "approvals"):
        samples = [r[1]["ms"][stage] for r in results if stage in r[1]["ms"]]
        if samples:
            print(stage, len(samples), stats(samples))


flash.read = local_read
for key in ("l9", "l9.meaning", "l9.adaptive"):
    toggles.set_switch(key, True, door="app_button")
with closing(memory.memory_open()) as db:
    for text in ("His sister started nursing school.", "The bike needs new tires.", "A trail runs around the lake."):
        db.execute("insert into memories(kind,text,status,created_at,updated_at) values('fact',?,'active',?,?)",
                   (text, time.time(), time.time()))
token = auth.mint_door_token("app", 1)["token"]
with socket.socket() as sock:
    sock.bind(("127.0.0.1", 0))
    base = "http://127.0.0.1:%d/phone/v1/turn/" % sock.getsockname()[1]
    daemon = uvicorn.Server(uvicorn.Config(server.public_app(), log_level="warning", access_log=False))
    thread = threading.Thread(target=daemon.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    try:
        bench()
    finally:
        daemon.should_exit = True
        thread.join(15)
        assert not thread.is_alive() and not embed.worker.ready()
tmp.cleanup()
