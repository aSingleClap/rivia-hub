"""Exercise the private socket and the tablet's real local model when available."""
import asyncio
import math
import os
import statistics
import time
from unittest.mock import patch

import _paths
_paths.add_code_to_path()
import rivia_embed as embed
import rivia_embed_worker as worker


async def main():
    assert worker.encode(["cold"], embed.DIM, 0.1) is None
    with patch.object(worker, "_endpoint", "unconnected.sock"):
        for bad in (None, {}, {"data": []}, {"data": [{"index": 0, "embedding": [float("nan")]}]}):
            with patch.object(worker, "_request", return_value=bad):
                assert worker.encode(["synthetic"], 1, 0.1) is None
    with (patch.object(worker, "_managed", True), patch.object(worker, "_endpoint", "test"),
          patch.object(worker, "encode", return_value=None) as model,
          patch.object(embed.subprocess, "run", side_effect=AssertionError("double timeout"))):
        assert embed.embed(["test"] * 32) is None
        assert model.call_count == 1
        assert embed.embed(["a " * 600], query=True) is None
        assert len(model.call_args.args[0][0].encode()) <= embed.QUERY_BYTES
        with embed._indexing:
            assert embed.embed(["short"], query=True) is None
        assert model.call_count == 2
        model.reset_mock()
        model.side_effect = lambda inputs, dim, timeout: [[1.0] for _ in inputs]
        assert len(embed.embed(["batch"] * 32)) == 32
        assert model.call_count == 8 and all(len(call.args[0]) <= 4 for call in model.call_args_list)
    if not os.path.isfile(embed.MODEL_PATH) or not os.access(worker.SERVER, os.X_OK):
        print("Local model unavailable, fallback checks passed")
        return
    task = asyncio.create_task(worker.supervise(embed.MODEL_PATH, embed.THREADS, lambda: True))
    try:
        start = time.monotonic()
        while not worker.ready() and time.monotonic() - start < 15:
            await asyncio.sleep(0.05)
        assert worker.ready()
        path = worker._endpoint
        assert os.stat(os.path.dirname(path)).st_mode & 0o777 == 0o700
        print("Startup ms", round((time.monotonic() - start) * 1000))
        texts = ["His sister Maya started nursing school.", "The tires need air."]
        times = []
        for _ in range(8):
            start = time.monotonic()
            a, b = await asyncio.to_thread(embed.embed, texts)
            q, = await asyncio.to_thread(embed.embed, [embed.QUERY_PREFIX + "how is my sibling doing"], query=True)
            times.append((time.monotonic() - start) * 1000)
            assert math.dist(a, q) < math.dist(b, q)
        print("Warm batch plus query median ms", round(statistics.median(times), 2))
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert not worker.ready() and not worker.managed() and not os.path.exists(path)


asyncio.run(main())
