# Typed turn latency

The phone can opt in to faster recorded text turns without changing live calls, voice, previews or private chats. The server keeps the existing response fields. It never sends a prompt to a new external service.

## Client contract

1. Queue the existing words POST with a unique message ID and the correct chat. A successful response may include `X-Rivia-Memory-Command: 1`. This header only identifies a pending command.
2. Request `GET /phone/v1/turn/context?after=<id>&fast=1&timing=1`. Keep existing `mem_max` and `use` parameters. Send this only for recorded, non-private typed messages with a matching words copy. Keep the private protocol and all other turn types unchanged.
3. Use the matching `memory.adaptive_result` for confirmed memory commands. A timer, command header or missing acknowledgement cannot establish success. Do not repeat recorded GETs as timing probes. They may report a pending action or mark a question shown.
4. Budget 1,500 ms for the whole ordinary tablet stage on the phone. Allow up to 5,000 ms for a recognized memory instruction. On timeout do not replay personal context, permissions or one-time results from a prior turn. A client timeout does not undo a server-side action.

The typed path waits up to 350 ms for the words copy, then reads the current mood and applies any matching fixed local cue to this reply. The existing deeper read runs once in the background. The `read` field can say `skipped` even though that read is still running. A client that omits `fast=1` retains the previous Flash wait.

## Measurements and limits

A recorded GET with `after` and `timing=1` returns a `timing` object containing `ms`, `outcome` and `fallback`. The local `turn-timing.db` holds up to 1,000 samples, written after the response. It contains an insertion sequence, Unix time and the same fixed measurement fields. Private, HEAD and preview requests produce no timing sample. A busy timing database may drop a sample.

- `ms.total` measures server context assembly only. It excludes the words POST, network, model generation, tool execution and client rendering. Concurrent stages overlap. Semantic and adaptive times are part of memory time.
- `outcome` reports whether both main branches returned, one failed or both failed. A successful branch may have used a fallback.
- `fallback` records the first reported condition from `late_words`, `cold`, `busy`, `timeout` or `unavailable`. An empty string means no condition was recorded.
- The 800 ms goal is a performance target. It does not forcibly cancel database writes. The worker query budget is at most 350 ms and may be shorter when a turn is already running late.

## Local model and rollback

The server supervises the optional local BGE model on a Unix socket in a private temporary directory. Configure the existing model with `RIVIA_EMBED_MODEL` and the server executable with `RIVIA_EMBED_SERVER` if their defaults differ. No network port or API key is needed. Search uses words when the worker cannot serve a fast query. The worker receives at most 192 UTF-8 bytes including the search prefix on a foreground query. Keyword search uses the original text. A background scan handles changed records and retries missed work at most a minute after the previous scan finishes. Database triggers invalidate obsolete vectors as part of the edit or deletion.

To revert the performance changes, the server operator can set `RIVIA_FAST_CONTEXT=0` before starting the server. This disables the worker, new indexing loop, local cues, fast request behavior, parallel extra reads, timing samples and caches. Existing database safeguards and prior timing rows remain. Older clients need no data migration.

## Reproduction

From the tablet directory with the server virtual environment active, run `python3 tests/bench_turn_speed.py`. It uses an isolated directory, synthetic records, a loopback server, a generated test token and simulated slow or failed reads. It uses the installed model when available. It prints separate context and combined words-plus-context percentiles for 100 turns. Verify that the local worker was ready before interpreting semantic timing. Run `rivia-tests` for the regression suites. Do not point the tests at a live server.
