"""Keep the local embedding model resident while the server has meaning search enabled.

The socket is inside a new mode-0700 directory in Termux's private temp area.
The worker owns no database connections, prompt cache, or network listener.
"""
import asyncio
import http.client
import json
import math
import os
import socket
import subprocess
import tempfile
import time
from contextlib import closing

import rivia_perf as perf

SERVER = os.environ.get("RIVIA_EMBED_SERVER", "/data/data/com.termux/files/usr/bin/llama-server")
_endpoint = None
_managed = False


def managed():
    return _managed


def ready():
    return _endpoint is not None


def _request(path, route, body=None, timeout=0.2):
    # A fresh local connection per job avoids sharing HTTP state across threads.
    with closing(socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)) as sock:
        sock.settimeout(timeout)
        sock.connect(path)
        with closing(http.client.HTTPConnection("localhost", timeout=timeout)) as conn:
            conn.sock = sock
            conn.request("POST" if body else "GET", route, body, {"Content-Type": "application/json"})
            with conn.getresponse() as response:
                if response.status != 200:
                    return None
                return json.loads(response.read(1024 * 1024))


def encode(texts, dimension, timeout):
    path = _endpoint
    if not path:
        perf.fallback("cold")
        return None
    try:
        body = json.dumps({"model": "bge", "input": texts}).encode()
        result = _request(path, "/v1/embeddings", body, timeout)
        if result:
            rows = sorted(result["data"], key=lambda row: row["index"])
            if [row["index"] for row in rows] == list(range(len(texts))):
                vectors = [row["embedding"] for row in rows]
                if all(len(v) == dimension and all(math.isfinite(x) for x in v)
                       and 0.98 < math.hypot(*v) < 1.02 for v in vectors):
                    return vectors
    except TimeoutError:
        perf.fallback("timeout")
        return None
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError):
        pass
    perf.fallback("unavailable")
    return None


def _healthy(path):
    try:
        return _request(path, "/health") == {"status": "ok"}
    except (OSError, http.client.HTTPException, ValueError):
        return False


def _stop(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


async def _serve(path, model, threads, available):
    global _endpoint
    env = {k: os.environ[k] for k in ("PATH", "LD_PRELOAD", "LD_LIBRARY_PATH", "TMPDIR", "HOME", "PREFIX")
           if k in os.environ}
    process = subprocess.Popen(
        [SERVER, "-m", model, "--host", path, "-t", str(threads), "-np", "1",
         "--embedding", "--pooling", "cls", "--embd-normalize", "2", "--cache-ram", "0",
         "--no-webui", "--log-disable"],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)
    try:
        started = time.monotonic()
        misses = 0
        while process.poll() is None and perf.enabled() and await asyncio.to_thread(available):
            if await asyncio.to_thread(_healthy, path):
                _endpoint = path
                misses = 0
            elif _endpoint:
                misses += 1
                if misses >= 3:
                    break
            elif time.monotonic() - started > 15:
                break
            await asyncio.sleep(2 if _endpoint else 0.1)
    finally:
        _endpoint = None
        await asyncio.to_thread(_stop, process)


async def supervise(model, threads, available):
    """Restart a failed worker with backoff. A cold worker never blocks a query."""
    global _managed
    _managed = True
    backoff = 1
    try:
        while True:
            started = time.monotonic()
            try:
                if not perf.enabled() or not await asyncio.to_thread(available):
                    await asyncio.sleep(3)
                    continue
                with tempfile.TemporaryDirectory(prefix="rv-") as directory:
                    await _serve(os.path.join(directory, "b.sock"), model, threads, available)
            except OSError:
                pass
            if time.monotonic() - started > 15:
                backoff = 1
            await asyncio.sleep(backoff)
            backoff = min(30, 2 * backoff)
    finally:
        _managed = False
