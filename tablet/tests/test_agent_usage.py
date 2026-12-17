"""Tests for core/rivia_agent_usage.py, body/rivia_heat.py, routine-tick hooks, and Hub agents section.

Throwaway temp dirs only; sets all RIVIA_* isolation env vars (including RIVIA_DB and
RIVIA_ADMIN_TOKEN_PATH) before any Rivia import. Never touches ~/rivia, ~/.rivia, ~/.claude, ~/.codex, or live code.
    python tests/test_agent_usage.py
"""
import ast
import inspect
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from unittest.mock import patch

import _paths
_paths.add_code_to_path()

TMP = tempfile.mkdtemp(prefix="rivia_agent_usage_")
RIVIA_DIR = os.path.join(TMP, "rivia")
DOT_DIR = os.path.join(TMP, "dot")
CLAUDE_DIR = os.path.join(TMP, "claude_projects")
CODEX_DIR = os.path.join(TMP, "codex_sessions")
POWER_DIR = os.path.join(TMP, "power")
THERMAL_DIR = os.path.join(TMP, "thermal")
os.makedirs(DOT_DIR, mode=0o700, exist_ok=True)

os.environ.update(
    HOME=TMP,
    RIVIA_DIR=RIVIA_DIR,
    RIVIA_HOME=RIVIA_DIR,
    RIVIA_DOTDIR=DOT_DIR,
    RIVIA_DB=os.path.join(TMP, "auth.db"),
    RIVIA_ADMIN_TOKEN_PATH=os.path.join(DOT_DIR, "admin_token"),
    RIVIA_GOOGLE_TOKEN_PATH=os.path.join(DOT_DIR, "google_token.json"),
    RIVIA_CLAUDE_PROJECTS_DIR=CLAUDE_DIR,
    RIVIA_CODEX_SESSIONS_DIR=CODEX_DIR,
)

import rivia_admin as admin  # noqa: E402
import rivia_agent_usage as usage  # noqa: E402
import rivia_auth as auth  # noqa: E402
import rivia_body_signals as body_signals  # noqa: E402
import rivia_heat as heat  # noqa: E402
import rivia_routines as routines  # noqa: E402

failed = 0


def ok(cond, label):
    global failed
    if cond:
        print("  ok ·", label)
    else:
        failed += 1
        print("FAIL ·", label)


def _iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _write(path: str, text: str | bytes, mtime: float | None = None) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    data = text.encode("utf-8") if isinstance(text, str) else text
    with open(path, "wb") as fh:
        fh.write(data)
    if mtime is not None:
        os.utime(path, (mtime, mtime))


def _talk_rows() -> list[dict]:
    if not os.path.isfile(routines.db_path()):
        return []
    con = sqlite3.connect(routines.db_path())
    try:
        con.row_factory = sqlite3.Row
        if not con.execute("select 1 from sqlite_master where type='table' and name='talk_queue'").fetchone():
            return []
        return [dict(r) for r in con.execute("select * from talk_queue order by id")]
    finally:
        con.close()


def _dump_all_tables(db_file: str) -> dict[str, list[tuple]]:
    if not os.path.isfile(db_file):
        return {}
    con = sqlite3.connect(db_file)
    try:
        tables = [
            row[0]
            for row in con.execute("select name from sqlite_master where type='table' order by name").fetchall()
        ]
        out: dict[str, list[tuple]] = {}
        for tbl in tables:
            out[tbl] = con.execute('select * from "%s"' % tbl.replace('"', '""')).fetchall()
        return out
    finally:
        con.close()


def _has_string(obj) -> bool:
    if isinstance(obj, str):
        return True
    if isinstance(obj, dict):
        return any(_has_string(k) or _has_string(v) for k, v in obj.items())
    if isinstance(obj, (list, tuple, set)):
        return any(_has_string(v) for v in obj)
    return False


class NoDecodeBytes(bytes):
    """bytes subclass whose .decode() and __str__() immediately fail."""

    def decode(self, *args, **kwargs):
        raise AssertionError("whole record must never be decoded to str")

    def __str__(self):
        raise AssertionError("whole record must never be converted to str")


class TrackedNoDecodeBytes(NoDecodeBytes):
    """NoDecodeBytes that tracks how many record objects/bytes are alive simultaneously."""

    alive_count = 0
    alive_bytes = 0
    max_alive_count = 0
    max_alive_bytes = 0

    def __new__(cls, data):
        obj = super().__new__(cls, data)
        cls.alive_count += 1
        cls.alive_bytes += len(obj)
        if cls.alive_count > cls.max_alive_count:
            cls.max_alive_count = cls.alive_count
        if cls.alive_bytes > cls.max_alive_bytes:
            cls.max_alive_bytes = cls.alive_bytes
        return obj

    def __del__(self):
        type(self).alive_count -= 1
        type(self).alive_bytes -= len(self)

    @classmethod
    def reset_tracking(cls):
        cls.alive_count = 0
        cls.alive_bytes = 0
        cls.max_alive_count = 0
        cls.max_alive_bytes = 0


# ── 0. Test isolation check ──
ok(auth.DB_PATH == os.path.join(TMP, "auth.db")
   and auth.admin_token_path() == os.path.join(DOT_DIR, "admin_token")
   and routines.db_path().startswith(TMP),
   "RIVIA_DB, RIVIA_ADMIN_TOKEN_PATH and routines.db are all isolated inside TMP")

NOW = float(datetime(2026, 12, 16, 18, 0, 0, tzinfo=timezone.utc).timestamp())
SECRET_CLAUDE = "SUPER_SECRET_CLAUDE_MESSAGE_9911"
SECRET_CODEX = "SUPER_SECRET_CODEX_PROMPT_8822"
SECRET_USER = "PRIVATE_USER_DIARY_ENTRY_7733"
SECRET_HUGE = "HUGE_SECRET_RECORD_BODY_6644"

# ── 1. Sum fake Claude transcripts + Codex sessions across 5h and 7d windows ──
claude_file_1 = os.path.join(CLAUDE_DIR, "project-main", "sess1.jsonl")
_write(
    claude_file_1,
    "\n".join([
        # User line with secret text, fake "input_tokens": 999999 string, AND look-alike usage -> ignored!
        json.dumps({
            "type": "user",
            "timestamp": _iso_utc(NOW - 120),
            "message": {
                "role": "user",
                "content": SECRET_USER + ' "input_tokens": 999999 {"usage":{"input_tokens":999999,"output_tokens":999999}}',
                "usage": {"input_tokens": 777777, "output_tokens": 111111},
            },
        }),
        # Assistant line whose message.content holds fake "input_tokens": 999999 AND nested look-alike usage,
        # plus real record["message"]["usage"] (chunk 1 of msg_01) -> ONLY real message.usage counted!
        json.dumps({
            "type": "assistant",
            "timestamp": _iso_utc(NOW - 2 * 3600),
            "toolUseResult": {"usage": {"input_tokens": 666666, "output_tokens": 666666}},
            "message": {
                "id": "msg_01",
                "role": "assistant",
                "content": [
                    {"type": "text", "text": SECRET_CLAUDE + ' "input_tokens": 999999'},
                    {"type": "tool_use", "input": {"usage": {"input_tokens": 888888, "output_tokens": 111111}}},
                ],
                "usage": {"input_tokens": 100, "output_tokens": 20, "cache_creation_input_tokens": 50, "cache_read_input_tokens": 30},
            },
        }),
        # Streaming chunk 2 for same msg_01 with final output_tokens=70 -> total = 100+70+50+30 = 250
        json.dumps({
            "type": "assistant",
            "timestamp": _iso_utc(NOW - 2 * 3600 + 5),
            "message": {
                "id": "msg_01",
                "role": "assistant",
                "content": [{"type": "text", "text": SECRET_CLAUDE}],
                "usage": {"input_tokens": 100, "output_tokens": 70, "cache_creation_input_tokens": 50, "cache_read_input_tokens": 30},
            },
        }),
        # Assistant line with ONLY nested look-alike usage inside content -> ignored!
        json.dumps({
            "type": "assistant",
            "timestamp": _iso_utc(NOW - 1800),
            "message": {
                "role": "assistant",
                "content": [
                    {"type": "text", "text": '"input_tokens": 999999'},
                    {"type": "tool_use", "input": {"usage": {"input_tokens": 555555, "output_tokens": 444444}}},
                ],
            },
        }),
        # Turn 6 hours ago -> outside 5h, inside 7d: total = 400 + 100 = 500
        json.dumps({
            "type": "assistant",
            "timestamp": _iso_utc(NOW - 6 * 3600),
            "message": {
                "role": "assistant",
                "content": [{"type": "text", "text": SECRET_CLAUDE}],
                "usage": {"input_tokens": 400, "output_tokens": 100},
            },
        }),
        # Turn 7d + 10s ago -> outside 7d (excluded)
        json.dumps({
            "type": "assistant",
            "timestamp": _iso_utc(NOW - 7 * 86400 - 10),
            "message": {
                "role": "assistant",
                "usage": {"input_tokens": 5000, "output_tokens": 5000},
            },
        }),
    ]) + "\n",
    mtime=NOW - 60,
)

# Claude project 2: Rivia's own agent job under rivia-agent-work (included!)
claude_file_2 = os.path.join(CLAUDE_DIR, "-data-home-rivia-agent-work-job42", "subagents", "agent-1.jsonl")
_write(
    claude_file_2,
    json.dumps({
        "type": "assistant",
        "timestamp": _iso_utc(NOW - 30 * 60),
        "message": {
            "role": "assistant",
            "content": [{"type": "text", "text": SECRET_CLAUDE}],
            "usage": {"input_tokens": 150, "output_tokens": 50, "cache_read_input_tokens": 100},
        },
    }) + "\n",
    mtime=NOW - 30,
)

# Claude old file (mtime 9 days ago -> skipped before reading)
claude_old_file = os.path.join(CLAUDE_DIR, "old-project", "ancient.jsonl")
_write(
    claude_old_file,
    json.dumps({
        "type": "assistant",
        "timestamp": _iso_utc(NOW - 10),
        "message": {"usage": {"input_tokens": 999999, "output_tokens": 1}},
    }) + "\n",
    mtime=NOW - 9 * 86400,
)

# Codex session 1: real rollout format with look-alikes, info=null, 3 turns + duplicate refresh
codex_file_1 = os.path.join(CODEX_DIR, "2026", "12", "16", "rollout-1.jsonl")
_write(
    codex_file_1,
    "\n".join([
        # response_item with look-alike token_count & info -> ignored!
        json.dumps({
            "timestamp": _iso_utc(NOW - 3600),
            "type": "response_item",
            "payload": {
                "type": "token_count",
                "role": "user",
                "content": [{"type": "input_text", "text": SECRET_CODEX + ' "input_tokens": 999999'}],
                "info": {"last_token_usage": {"input_tokens": 999999, "output_tokens": 999999, "total_tokens": 1999998}},
            },
        }),
        # event_msg with payload.type != token_count carrying a nested look-alike info -> ignored!
        json.dumps({
            "timestamp": _iso_utc(NOW - 3550),
            "type": "event_msg",
            "payload": {
                "type": "agent_message",
                "message": SECRET_CODEX + ' "token_count" "input_tokens": 999999',
                "info": {"last_token_usage": {"total_tokens": 888888}},
            },
        }),
        # Empty token_count event (info is null)
        json.dumps({
            "timestamp": _iso_utc(NOW - 3500),
            "type": "event_msg",
            "payload": {"type": "token_count", "info": None},
        }),
        # Turn 1 (3 days ago -> outside 5h, inside 7d): delta = 700
        json.dumps({
            "timestamp": _iso_utc(NOW - 3 * 86400),
            "type": "event_msg",
            "payload": {
                "type": "token_count",
                "info": {
                    "total_token_usage": {"input_tokens": 600, "cached_input_tokens": 200, "output_tokens": 100, "total_tokens": 700},
                    "last_token_usage": {"input_tokens": 600, "cached_input_tokens": 200, "output_tokens": 100, "total_tokens": 700},
                },
            },
        }),
        # Turn 2 (1 hour ago -> in 5h and 7d): delta = 300; carries fake sibling "extra" look-alike
        json.dumps({
            "timestamp": _iso_utc(NOW - 3600),
            "type": "event_msg",
            "payload": {
                "type": "token_count",
                "extra": {"last_token_usage": {"total_tokens": 999999}},
                "info": {
                    "total_token_usage": {"input_tokens": 850, "cached_input_tokens": 300, "output_tokens": 150, "total_tokens": 1000},
                    "last_token_usage": {"input_tokens": 250, "cached_input_tokens": 100, "output_tokens": 50, "total_tokens": 300},
                },
            },
        }),
        # Duplicate status refresh with same total_token_usage=1000 (must NOT double count!)
        json.dumps({
            "timestamp": _iso_utc(NOW - 3590),
            "type": "event_msg",
            "payload": {
                "type": "token_count",
                "info": {
                    "total_token_usage": {"input_tokens": 850, "cached_input_tokens": 300, "output_tokens": 150, "total_tokens": 1000},
                    "last_token_usage": {"input_tokens": 250, "cached_input_tokens": 100, "output_tokens": 50, "total_tokens": 300},
                },
            },
        }),
        # Turn 3 (10 min ago -> in 5h and 7d): delta = 200
        json.dumps({
            "timestamp": _iso_utc(NOW - 600),
            "type": "event_msg",
            "payload": {
                "type": "token_count",
                "info": {
                    "total_token_usage": {"input_tokens": 1000, "output_tokens": 200, "total_tokens": 1200},
                    "last_token_usage": {"input_tokens": 150, "output_tokens": 50, "total_tokens": 200},
                },
            },
        }),
        # Turn 8 days ago -> outside 7d
        json.dumps({
            "timestamp": _iso_utc(NOW - 8 * 86400),
            "type": "event_msg",
            "payload": {
                "type": "token_count",
                "info": {
                    "last_token_usage": {"input_tokens": 9000, "output_tokens": 1000, "total_tokens": 10000},
                },
            },
        }),
    ]) + "\n",
    mtime=NOW - 30,
)

# Monkeypatch parsers + block json.loads to prove:
#   - whole records are NEVER json.loads-decoded,
#   - parsers receive raw bytes and return ONLY numeric values (zero strings),
#   - file cache stores ONLY numeric entries (zero strings).
parser_returns: list[object] = []
parser_inputs_are_bytes: list[bool] = []
_orig_parse_claude = usage._parse_claude_line
_orig_parse_codex = usage._parse_codex_line


def _spy_claude(line: bytes):
    parser_inputs_are_bytes.append(isinstance(line, bytes))
    r = _orig_parse_claude(line)
    if r is not None:
        parser_returns.append(r)
    return r


def _spy_codex(line: bytes):
    parser_inputs_are_bytes.append(isinstance(line, bytes))
    r = _orig_parse_codex(line)
    if r is not None:
        parser_returns.append(r)
    return r


usage.reset_state()
with patch.object(usage, "_parse_claude_line", side_effect=_spy_claude), \
        patch.object(usage, "_parse_codex_line", side_effect=_spy_codex), \
        patch.object(json, "loads", side_effect=AssertionError("json.loads must never decode log records")):
    est = usage.estimate(NOW)

ok(est["as_of"] == NOW, "estimate returns as_of matching now")
ok(est["claude"] == {"tokens_5h": 550, "turns_5h": 2, "tokens_7d": 1050, "turns_7d": 3},
   "claude sums 5h (250+300=550, 2 turns) and 7d (+500=1050, 3 turns), ignoring fake text & look-alikes: %s" % est["claude"])
ok(est["codex"] == {"tokens_5h": 500, "turns_5h": 2, "tokens_7d": 1200, "turns_7d": 3},
   "codex sums 5h (300+200=500, 2 turns) and 7d (+700=1200, 3 turns), ignoring non-token_count & look-alikes: %s" % est["codex"])
ok(parser_inputs_are_bytes and all(parser_inputs_are_bytes),
   "parsers operate strictly on raw bytes records")
ok(len(parser_returns) >= 6 and not any(_has_string(r) for r in parser_returns),
   "monkeypatched parsers returned strictly numeric tuples (zero string fields from any record)")
ok(all(not _has_string(val) for val in usage._FILE_CACHE.values()),
   "file cache values hold strictly numeric entries (zero strings stored)")

# ── 2. Strict single structural path per tool + never decode huge record to str ──
alt_dir = os.path.join(TMP, "alt_paths")
_write(
    os.path.join(alt_dir, "claude", "alt.jsonl"),
    "\n".join([
        # Alternative Claude path 1: top-level usage (no message.usage) -> MUST count ZERO
        json.dumps({"type": "assistant", "timestamp": _iso_utc(NOW - 30), "usage": {"input_tokens": 5000, "output_tokens": 1000}}),
        # Alternative Claude path 2: role-only (no top-level "type": "assistant") -> MUST count ZERO
        json.dumps({"timestamp": _iso_utc(NOW - 30), "message": {"role": "assistant", "usage": {"input_tokens": 5000, "output_tokens": 1000}}}),
        # Alternative Claude path 3: non-assistant top-level type with message.role=="assistant" -> MUST count ZERO
        json.dumps({"type": "progress", "timestamp": _iso_utc(NOW - 30), "message": {"role": "assistant", "usage": {"input_tokens": 5000, "output_tokens": 1000}}}),
    ]) + "\n",
    mtime=NOW - 5,
)
_write(
    os.path.join(alt_dir, "codex", "alt.jsonl"),
    "\n".join([
        # Alternative Codex path 1: top-level type=="token_count" with top-level usage -> MUST count ZERO
        json.dumps({"timestamp": _iso_utc(NOW - 30), "type": "token_count", "usage": {"input_tokens": 4000, "output_tokens": 1000}}),
        # Alternative Codex path 2: top-level type=="token_count" with top-level last_token_usage -> MUST count ZERO
        json.dumps({"timestamp": _iso_utc(NOW - 30), "type": "token_count", "last_token_usage": {"total_tokens": 4000}}),
        # Alternative Codex path 3: top-level type=="token_count" with top-level info -> MUST count ZERO
        json.dumps({"timestamp": _iso_utc(NOW - 30), "type": "token_count", "info": {"last_token_usage": {"total_tokens": 4000}}}),
        # Alternative Codex path 4: event_msg with top-level last_token_usage outside payload.info -> MUST count ZERO
        json.dumps({"timestamp": _iso_utc(NOW - 30), "type": "event_msg", "payload": {"type": "token_count"}, "last_token_usage": {"total_tokens": 4000}}),
    ]) + "\n",
    mtime=NOW - 5,
)
est_alt = usage.estimate(NOW, claude_dir=os.path.join(alt_dir, "claude"), codex_dir=os.path.join(alt_dir, "codex"))
ok(est_alt["claude"] == {"tokens_5h": 0, "turns_5h": 0, "tokens_7d": 0, "turns_7d": 0}
   and est_alt["codex"] == {"tokens_5h": 0, "turns_5h": 0, "tokens_7d": 0, "turns_7d": 0},
   "alternative Claude (top-level usage / role-only) and Codex (top-level tokens) paths count ZERO: %s" % est_alt)

# Duplicate-key strict-path regressions (later duplicate key must overwrite earlier nested state!)
dup_dir = os.path.join(TMP, "dup_keys")
ts_iso = _iso_utc(NOW - 20).encode("ascii")
_write(
    os.path.join(dup_dir, "codex", "dup.jsonl"),
    b"\n".join([
        # Duplicate payload: first payload has info with 99999, second payload has type=token_count and NO info -> 0!
        (b'{"timestamp":"' + ts_iso + b'","type":"event_msg",'
         b'"payload":{"type":"other","info":{"last_token_usage":{"total_tokens":99999}}},'
         b'"payload":{"type":"token_count"}}'),
        # Duplicate info: first info has 99999, second info is null -> 0!
        (b'{"timestamp":"' + ts_iso + b'","type":"event_msg",'
         b'"payload":{"type":"token_count","info":{"last_token_usage":{"total_tokens":99999}},"info":null}}'),
        # Duplicate top-level type: event_msg overwritten by response_item -> 0!
        (b'{"timestamp":"' + ts_iso + b'","type":"event_msg","type":"response_item",'
         b'"payload":{"type":"token_count","info":{"last_token_usage":{"total_tokens":99999}}}}'),
    ]) + b"\n",
    mtime=NOW - 5,
)
_write(
    os.path.join(dup_dir, "claude", "dup.jsonl"),
    b"\n".join([
        # Duplicate message: first message has usage 99999, second message has no usage -> 0!
        (b'{"type":"assistant","timestamp":"' + ts_iso + b'",'
         b'"message":{"usage":{"input_tokens":99999}},"message":{"content":"hi"}}'),
        # Duplicate usage inside message: first has 99999, second is null -> 0!
        (b'{"type":"assistant","timestamp":"' + ts_iso + b'",'
         b'"message":{"usage":{"input_tokens":99999},"usage":null}}'),
        # Duplicate top-level type: assistant overwritten by user -> 0!
        (b'{"type":"assistant","type":"user","timestamp":"' + ts_iso + b'",'
         b'"message":{"usage":{"input_tokens":99999}}}'),
    ]) + b"\n",
    mtime=NOW - 5,
)
est_dup = usage.estimate(NOW, claude_dir=os.path.join(dup_dir, "claude"), codex_dir=os.path.join(dup_dir, "codex"))
ok(est_dup["claude"] == {"tokens_5h": 0, "turns_5h": 0, "tokens_7d": 0, "turns_7d": 0}
   and est_dup["codex"] == {"tokens_5h": 0, "turns_5h": 0, "tokens_7d": 0, "turns_7d": 0},
   "duplicate payload/info/message/usage/type keys never combine stale state across duplicates: %s" % est_dup)

for case, token_fields, expected_tokens in [
    ("null", b'"input_tokens":99999,"input_tokens":null', 0),
    ("negative", b'"input_tokens":99999,"input_tokens":-1', 0),
    ("oversized", b'"input_tokens":99999,"input_tokens":1000000000000000', 0),
    ("integer", b'"input_tokens":5,"input_tokens":7', 7),
]:
    claude_dir = os.path.join(dup_dir, case, "claude")
    codex_dir = os.path.join(dup_dir, case, "codex")
    _write(
        os.path.join(claude_dir, "dup.jsonl"),
        b'{"type":"assistant","timestamp":"' + ts_iso + b'",'
        b'"message":{"usage":{' + token_fields + b'}}}\n',
        mtime=NOW - 5,
    )
    _write(
        os.path.join(codex_dir, "dup.jsonl"),
        b'{"type":"event_msg","timestamp":"' + ts_iso + b'",'
        b'"payload":{"type":"token_count","info":{"last_token_usage":{'
        + token_fields + b'}}}}\n',
        mtime=NOW - 5,
    )
    estimate_dup_tokens = usage.estimate(NOW, claude_dir=claude_dir, codex_dir=codex_dir)
    for tool in ("claude", "codex"):
        ok(estimate_dup_tokens[tool]["tokens_5h"] == expected_tokens,
           "%s duplicate input_tokens ending in %s counts %d tokens" % (tool, case, expected_tokens))

# Streaming generator + max-alive-record regression + end-to-end NoDecodeBytes guard + whole-module AST check
ok(inspect.isgeneratorfunction(usage._tail_lines),
   "_tail_lines is a generator function (streams one line at a time, never returns a list)")

huge_text = (SECRET_HUGE + " ") * 4000  # ~116 KB
huge_claude_bytes = NoDecodeBytes(json.dumps({
    "type": "assistant",
    "timestamp": _iso_utc(NOW - 15),
    "message": {
        "id": "msg_huge",
        "content": [{"type": "text", "text": huge_text}],
        "usage": {"input_tokens": 42, "output_tokens": 8},
    },
}).encode("utf-8"))
huge_codex_bytes = NoDecodeBytes(json.dumps({
    "timestamp": _iso_utc(NOW - 15),
    "type": "event_msg",
    "payload": {
        "type": "token_count",
        "extra_blob": huge_text,
        "info": {"last_token_usage": {"input_tokens": 30, "output_tokens": 10, "total_tokens": 40}},
    },
}).encode("utf-8"))

p_hc = usage._parse_claude_line(huge_claude_bytes)
p_hx = usage._parse_codex_line(huge_codex_bytes)
ok(p_hc is not None and p_hc[1] == 50 and p_hx is not None and p_hx[1] == 40,
   "NoDecodeBytes huge records parse cleanly without calling .decode() or str()")

# Multi-record streaming file (20 x ~20 KiB = ~400 KiB Claude + 10 x ~20 KiB = ~200 KiB Codex):
# verifies _tail_lines yields a real generator, at most 1 record is alive at a time, and NoDecodeBytes
# stays enforced both on os.read chunks AND on every yielded record entering the parsers.
stream_dir = os.path.join(TMP, "stream_nodecode")
pad_20k = (SECRET_HUGE + " ") * 700  # ~20.3 KiB per line
claude_20_lines = b"".join(
    json.dumps({
        "type": "assistant",
        "timestamp": _iso_utc(NOW - 10 - i),
        "message": {
            "content": [{"type": "text", "text": pad_20k}],
            "usage": {"input_tokens": 3, "output_tokens": 2},
        },
    }).encode("utf-8") + b"\n"
    for i in range(20)
)
codex_10_lines = b"".join(
    json.dumps({
        "timestamp": _iso_utc(NOW - 10 - i),
        "type": "event_msg",
        "payload": {
            "type": "token_count",
            "note": pad_20k,
            "info": {"last_token_usage": {"input_tokens": 4, "output_tokens": 3, "total_tokens": 7}},
        },
    }).encode("utf-8") + b"\n"
    for i in range(10)
)
_write(os.path.join(stream_dir, "claude", "stream.jsonl"), claude_20_lines, mtime=NOW - 5)
_write(os.path.join(stream_dir, "codex", "stream.jsonl"), codex_10_lines, mtime=NOW - 4)
_orig_os_read = os.read
_orig_tail_lines = usage._tail_lines


def _nodecode_os_read(fd, n):
    return NoDecodeBytes(_orig_os_read(fd, n))


class _FailStr(str):
    def __new__(cls, *args, **kwargs):
        raise AssertionError("str() must not be called during estimate")


tail_was_generator: list[bool] = []
parsed_alive_peaks: list[tuple[int, int]] = []


def _tracked_tail_lines(*args, **kwargs):
    gen = _orig_tail_lines(*args, **kwargs)
    tail_was_generator.append(inspect.isgenerator(gen))
    for rec in gen:
        tracked = TrackedNoDecodeBytes(rec)
        rec = b""
        yield tracked
        tracked = b""


def _guard_parse_claude(line):
    assert isinstance(line, TrackedNoDecodeBytes), "parser must receive TrackedNoDecodeBytes"
    parsed_alive_peaks.append((TrackedNoDecodeBytes.alive_count, TrackedNoDecodeBytes.alive_bytes))
    return _orig_parse_claude(line)


def _guard_parse_codex(line):
    assert isinstance(line, TrackedNoDecodeBytes), "parser must receive TrackedNoDecodeBytes"
    parsed_alive_peaks.append((TrackedNoDecodeBytes.alive_count, TrackedNoDecodeBytes.alive_bytes))
    return _orig_parse_codex(line)


TrackedNoDecodeBytes.reset_tracking()
usage.reset_state()
with patch.object(os, "read", new=_nodecode_os_read), \
        patch.object(usage, "_tail_lines", new=_tracked_tail_lines), \
        patch.object(usage, "_parse_claude_line", new=_guard_parse_claude), \
        patch.object(usage, "_parse_codex_line", new=_guard_parse_codex), \
        patch.object(usage, "str", _FailStr, create=True):
    est_huge = usage.estimate(
        NOW,
        claude_dir=os.path.join(stream_dir, "claude"),
        codex_dir=os.path.join(stream_dir, "codex"),
    )

ok(est_huge["claude"] == {"tokens_5h": 100, "turns_5h": 20, "tokens_7d": 100, "turns_7d": 20}
   and est_huge["codex"] == {"tokens_5h": 70, "turns_5h": 10, "tokens_7d": 70, "turns_7d": 10},
   "streaming estimate() parses 20 Claude + 10 Codex huge records without decoding to str: %s" % est_huge)
ok(len(tail_was_generator) == 2 and all(tail_was_generator),
   "_tail_lines returned a true generator for every file scanned")
ok(len(parsed_alive_peaks) == 30
   and TrackedNoDecodeBytes.max_alive_count == 1
   and TrackedNoDecodeBytes.max_alive_bytes < len(claude_20_lines) // 10
   and TrackedNoDecodeBytes.alive_count == 0,
   "at most 1 record alive at once during streaming (max_count=%d, max_bytes=%d vs file=%d, end_alive=%d)"
   % (TrackedNoDecodeBytes.max_alive_count, TrackedNoDecodeBytes.max_alive_bytes,
      len(claude_20_lines), TrackedNoDecodeBytes.alive_count))

# Whole-module AST check (no helper function anywhere in rivia_agent_usage.py may call .decode, .splitlines, or json.loads)
src_tree = ast.parse(open(usage.__file__, encoding="utf-8").read())
bad_attrs = []
for node in ast.walk(src_tree):
    if isinstance(node, ast.Attribute) and node.attr in ("decode", "splitlines", "loads"):
        bad_attrs.append(node.attr)
ok(not bad_attrs, "whole-module AST check: rivia_agent_usage.py has zero .decode/.splitlines/.loads calls: %s" % bad_attrs)

# ── 3. Integers > 15 digits skipped (never raise) & split strictly on b"\n" (U+2028/U+2029 safe) ──
edge_dir = os.path.join(TMP, "int_and_sep_test")
# 16-digit integer, 5000-digit integer (exceeds Python 4300-digit int() limit), valid 15-digit integer,
# and valid record containing raw UTF-8 U+2028 (LS) and U+2029 (PS) bytes inside message text.
rec_16d = b'{"type":"assistant","timestamp":"' + _iso_utc(NOW - 20).encode() + b'","message":{"usage":{"input_tokens":100,"output_tokens":9999999999999999}}}'
rec_5000d = b'{"type":"assistant","timestamp":"' + _iso_utc(NOW - 20).encode() + b'","message":{"usage":{"input_tokens":' + (b"9" * 5000) + b'}}}'
rec_15d = b'{"type":"assistant","timestamp":"' + _iso_utc(NOW - 20).encode() + b'","message":{"usage":{"input_tokens":100000000000000}}}'
rec_u2028 = (
    b'{"type":"assistant","timestamp":"' + _iso_utc(NOW - 10).encode()
    + b'","message":{"content":"line1\xe2\x80\xa8line2\xe2\x80\xa9line3\rline4","usage":{"input_tokens":75,"output_tokens":25}}}'
)
_write(
    os.path.join(edge_dir, "claude", "edges.jsonl"),
    b"\n".join([rec_16d, rec_5000d, rec_15d, rec_u2028]) + b"\n",
    mtime=NOW - 5,
)
codex_5000d = b'{"timestamp":"' + _iso_utc(NOW - 20).encode() + b'","type":"event_msg","payload":{"type":"token_count","info":{"last_token_usage":{"total_tokens":' + (b"8" * 5000) + b'}}}}'
codex_u2028 = (
    b'{"timestamp":"' + _iso_utc(NOW - 10).encode()
    + b'","type":"event_msg","payload":{"type":"token_count","note":"a\xe2\x80\xa8b\xe2\x80\xa9c","info":{"last_token_usage":{"total_tokens":33}}}}'
)
_write(
    os.path.join(edge_dir, "codex", "edges.jsonl"),
    b"\n".join([codex_5000d, codex_u2028]) + b"\n",
    mtime=NOW - 5,
)
est_edge = usage.estimate(NOW, claude_dir=os.path.join(edge_dir, "claude"), codex_dir=os.path.join(edge_dir, "codex"))
ok(est_edge["claude"] == {"tokens_5h": 100000000000100, "turns_5h": 2, "tokens_7d": 100000000000100, "turns_7d": 2},
   "claude skips 16-digit and 5000-digit ints without raising, accepts 15-digit int and U+2028/U+2029 record: %s" % est_edge["claude"])
ok(est_edge["codex"] == {"tokens_5h": 33, "turns_5h": 1, "tokens_7d": 33, "turns_7d": 1},
   "codex skips 5000-digit int without raising and preserves U+2028/U+2029 record split only on b'\\n': %s" % est_edge["codex"])

# ── 4. Tail reader: exact line-start preservation, mid-line drop, and Codex truncated cumulative baseline ──
tail_dir = os.path.join(TMP, "tail_test")
line_a = json.dumps({
    "type": "assistant",
    "timestamp": _iso_utc(NOW - 120),
    "message": {"role": "assistant", "usage": {"input_tokens": 80000, "output_tokens": 10000}},
}).encode("utf-8") + b"\n"
line_b = json.dumps({
    "type": "assistant",
    "timestamp": _iso_utc(NOW - 60),
    "message": {"role": "assistant", "usage": {"input_tokens": 70, "output_tokens": 30}},
}).encode("utf-8") + b"\n"
exact_file = os.path.join(tail_dir, "proj", "exact.jsonl")
_write(exact_file, line_a + line_b, mtime=NOW - 10)
line_b_bytes = len(line_b)

# Seek lands EXACTLY on the start of line_b (probe byte before seek_offset is b'\n') -> line_b MUST be kept!
usage.reset_state()
est_exact = usage.estimate(NOW, claude_dir=tail_dir, codex_dir=os.path.join(TMP, "empty_codex"), max_tail_bytes=line_b_bytes)
ok(est_exact["claude"] == {"tokens_5h": 100, "turns_5h": 1, "tokens_7d": 100, "turns_7d": 1},
   "tail reader keeps first line when seek lands exactly on a line start (probe byte == b'\\n'): %s" % est_exact["claude"])

# Seek lands 1 byte INSIDE line_b (probe byte is b'{', != b'\n') -> partial line_b dropped!
usage.reset_state()
est_mid = usage.estimate(NOW, claude_dir=tail_dir, codex_dir=os.path.join(TMP, "empty_codex"), max_tail_bytes=line_b_bytes - 1)
ok(est_mid["claude"] == {"tokens_5h": 0, "turns_5h": 0, "tokens_7d": 0, "turns_7d": 0},
   "tail reader drops partial first line when seek lands mid-line: %s" % est_mid["claude"])

# Missing/invalid timestamp skipped (never given file mtime)
ts_dir = os.path.join(TMP, "no_ts_test")
_write(
    os.path.join(ts_dir, "claude", "notime.jsonl"),
    "\n".join([
        json.dumps({"type": "assistant", "message": {"usage": {"input_tokens": 500, "output_tokens": 500}}}),
        json.dumps({"type": "assistant", "timestamp": "not-a-timestamp", "message": {"usage": {"input_tokens": 400, "output_tokens": 400}}}),
        json.dumps({"type": "assistant", "timestamp": _iso_utc(NOW - 30), "message": {"usage": {"input_tokens": 12, "output_tokens": 8}}}),
    ]) + "\n",
    mtime=NOW - 5,
)
_write(
    os.path.join(ts_dir, "codex", "notime.jsonl"),
    "\n".join([
        json.dumps({"type": "event_msg", "payload": {"type": "token_count", "info": {"last_token_usage": {"total_tokens": 999}}}}),
        json.dumps({"timestamp": "bad-date", "type": "event_msg", "payload": {"type": "token_count", "info": {"last_token_usage": {"total_tokens": 888}}}}),
        json.dumps({"timestamp": _iso_utc(NOW - 20), "type": "event_msg", "payload": {"type": "token_count", "info": {"last_token_usage": {"total_tokens": 25}}}}),
    ]) + "\n",
    mtime=NOW - 5,
)
est_nots = usage.estimate(NOW, claude_dir=os.path.join(ts_dir, "claude"), codex_dir=os.path.join(ts_dir, "codex"))
ok(est_nots["claude"] == {"tokens_5h": 20, "turns_5h": 1, "tokens_7d": 20, "turns_7d": 1},
   "claude records without a valid timestamp are skipped (never given file mtime): %s" % est_nots["claude"])
ok(est_nots["codex"] == {"tokens_5h": 25, "turns_5h": 1, "tokens_7d": 25, "turns_7d": 1},
   "codex records without a valid timestamp are skipped (never given file mtime): %s" % est_nots["codex"])

# Codex cumulative-only in a truncated tail: first sample is baseline only
codex_trunc_dir = os.path.join(TMP, "codex_trunc")
pad = json.dumps({"timestamp": _iso_utc(NOW - 1000), "type": "response_item", "payload": {"text": "p" * 400}}) + "\n"
c_turn1 = json.dumps({
    "timestamp": _iso_utc(NOW - 200),
    "type": "event_msg",
    "payload": {"type": "token_count", "info": {"total_token_usage": {"total_tokens": 5000}}},
}) + "\n"
c_turn2 = json.dumps({
    "timestamp": _iso_utc(NOW - 100),
    "type": "event_msg",
    "payload": {"type": "token_count", "info": {"total_token_usage": {"total_tokens": 5350}}},
}) + "\n"
c_turn3 = json.dumps({
    "timestamp": _iso_utc(NOW - 50),
    "type": "event_msg",
    "payload": {"type": "token_count", "info": {"total_token_usage": {"total_tokens": 5500}}},
}) + "\n"
_write(os.path.join(codex_trunc_dir, "rollout-cum.jsonl"), pad + c_turn1 + c_turn2 + c_turn3, mtime=NOW - 5)
tail_cap = len((c_turn1 + c_turn2 + c_turn3).encode("utf-8"))
est_ct = usage.estimate(NOW, claude_dir=os.path.join(TMP, "empty_c"), codex_dir=codex_trunc_dir, max_tail_bytes=tail_cap)
ok(est_ct["codex"] == {"tokens_5h": 500, "turns_5h": 2, "tokens_7d": 500, "turns_7d": 2},
   "codex truncated tail treats first cumulative total (5000) as baseline only, counting deltas 350+150=500: %s" % est_ct["codex"])

# ── 5. Budget accounting (probe byte + partial read before OSError), FIFO safety, and cache ──
budget_dir = os.path.join(TMP, "budget_test")
newest_f = os.path.join(budget_dir, "newest.jsonl")
middle_f = os.path.join(budget_dir, "middle.jsonl")
older_f = os.path.join(budget_dir, "older.jsonl")
newest_line = json.dumps({
    "type": "assistant",
    "timestamp": _iso_utc(NOW - 10),
    "message": {"content": "a" * 300, "usage": {"input_tokens": 60, "output_tokens": 40}},
}) + "\n"
middle_line = json.dumps({
    "type": "assistant",
    "timestamp": _iso_utc(NOW - 15),
    "message": {"content": "m" * 300, "usage": {"input_tokens": 200, "output_tokens": 50}},
}) + "\n"
older_line = json.dumps({
    "type": "assistant",
    "timestamp": _iso_utc(NOW - 20),
    "message": {"content": "b" * 300, "usage": {"input_tokens": 900, "output_tokens": 100}},
}) + "\n"
_write(newest_f, newest_line, mtime=NOW - 10)
_write(middle_f, middle_line, mtime=NOW - 100)
_write(older_f, older_line, mtime=NOW - 500)

# Real FIFO with .jsonl suffix: must NEVER block!
fifo_path = os.path.join(budget_dir, "trap.jsonl")
os.mkfifo(fifo_path)
os.utime(fifo_path, (NOW - 1, NOW - 1))

# Measure actual OS bytes read with a counting wrapper across full + truncated reads (probe byte included!)
newest_size = os.path.getsize(newest_f)
budget_limit = newest_size + 120  # reads newest_f in full + truncated middle_f (with probe byte), never older_f!
os_bytes_read = [0]


def _counting_os_read(fd, n):
    data = _orig_os_read(fd, n)
    os_bytes_read[0] += len(data)
    return data


usage.reset_state()
with patch.object(os, "read", side_effect=_counting_os_read):
    est_bud = usage.estimate(
        NOW,
        claude_dir=budget_dir,
        codex_dir=os.path.join(TMP, "empty_x"),
        max_total_bytes=budget_limit,
    )
ok(est_bud["claude"] == {"tokens_5h": 100, "turns_5h": 1, "tokens_7d": 100, "turns_7d": 1},
   "FIFO skipped without blocking and aggregate budget stops before older file: %s" % est_bud["claude"])
ok(os_bytes_read[0] == budget_limit and os_bytes_read[0] <= budget_limit,
   "counting os.read wrapper verifies probe byte + tail strictly respect budget (%d == %d bytes)" % (os_bytes_read[0], budget_limit))

# Partial read before OSError is STILL charged against aggregate budget (and not poisoned into cache)
err_dir = os.path.join(TMP, "oserror_budget")
err_f1 = os.path.join(err_dir, "f1.jsonl")
err_f2 = os.path.join(err_dir, "f2.jsonl")
_write(err_f1, newest_line, mtime=NOW - 5)
_write(err_f2, older_line, mtime=NOW - 20)
err_budget = 150
err_bytes = [0]
err_calls = [0]


def _partial_error_os_read(fd, n):
    err_calls[0] += 1
    if err_calls[0] == 1:
        # First chunk returns 100 bytes from f1
        data = _orig_os_read(fd, min(n, 100))
        err_bytes[0] += len(data)
        return data
    if err_calls[0] == 2:
        # Second chunk on f1 fails with OSError after 100 bytes were already read!
        raise OSError("simulated I/O error")
    data = _orig_os_read(fd, n)
    err_bytes[0] += len(data)
    return data


usage.reset_state()
with patch.object(os, "read", side_effect=_partial_error_os_read):
    usage.estimate(NOW, claude_dir=err_dir, codex_dir=os.path.join(TMP, "empty_x2"), max_total_bytes=err_budget)
ok(err_bytes[0] <= err_budget,
   "partial read before OSError is charged to aggregate budget (%d <= %d bytes)" % (err_bytes[0], err_budget))
ok(all(key[1] != err_f1 for key in usage._FILE_CACHE),
   "failed OSError read is not poisoned into _FILE_CACHE")

# Cache hit: second estimate() on unchanged files does NOT call _tail_lines again
usage.reset_state()
est_first = usage.estimate(NOW, claude_dir=budget_dir, codex_dir=os.path.join(TMP, "empty_x"), max_total_bytes=newest_size)
with patch.object(usage, "_tail_lines", side_effect=AssertionError("cache hit must not reread unchanged file")):
    est_cached = usage.estimate(
        NOW + 15,
        claude_dir=budget_dir,
        codex_dir=os.path.join(TMP, "empty_x"),
        max_total_bytes=newest_size,
    )
ok(est_first["claude"] == est_cached["claude"] == {"tokens_5h": 100, "turns_5h": 1, "tokens_7d": 100, "turns_7d": 1},
   "unchanged file hits (path, size, mtime) cache without rereading from disk")

# Modifying the file invalidates the cache and triggers a reread
_write(newest_f, newest_line + json.dumps({
    "type": "assistant",
    "timestamp": _iso_utc(NOW - 5),
    "message": {"usage": {"input_tokens": 30, "output_tokens": 20}},
}) + "\n", mtime=NOW - 2)
est_updated = usage.estimate(NOW, claude_dir=budget_dir, codex_dir=os.path.join(TMP, "empty_x"))
ok(est_updated["claude"]["tokens_5h"] == 1400,
   "modified file invalidates cache and rereads updated usage (150+250+1000=1400): %s" % est_updated["claude"])

# ── 6. Missing config -> always 'unknown' (never guesses limits, never creates routines.db) ──
ok(not os.path.exists(usage.config_path()), "no agent_usage.json exists yet")
ok(usage.level(est) == "unknown", "missing config -> overall level is 'unknown'")
ok(usage.level(est, tool="claude") == "unknown" and usage.level(est, tool="codex") == "unknown",
   "missing config -> both tools are 'unknown'")
ok(not os.path.exists(routines.db_path()), "read-only estimate/level never creates routines.db")

# ── 7. Threshold rounding: compare UNROUNDED percent to 80 (79.96 -> ok, NO warning!) ──
est_7996 = {
    "claude": {"tokens_5h": 7996, "turns_5h": 10, "tokens_7d": 7996, "turns_7d": 10},
    "codex": {"tokens_5h": 0, "turns_5h": 0, "tokens_7d": 0, "turns_7d": 0},
    "as_of": NOW,
}
lim_10k = {"claude_5h_tokens": 10000, "claude_week_tokens": 50000, "codex_5h_tokens": 10000, "codex_week_tokens": 50000}
ok(usage.level(est_7996, limits=lim_10k, tool="claude") == "ok",
   "79.96% unrounded (rounds to 80.0 at 1 decimal) is STILL 'ok', not 'high'")
chk_7996 = usage.check(now=NOW, estimate_data=est_7996, limits=lim_10k)
ok(chk_7996["warned"] == [] and not os.path.exists(routines.db_path()),
   "79.96% does NOT enqueue any warning and does not create routines.db")

# ── 8. Local config ~/rivia/agent_usage.json controls ok vs high (>= 80%) ──
os.makedirs(RIVIA_DIR, exist_ok=True)
with open(usage.config_path(), "w", encoding="utf-8") as fh:
    json.dump({
        "claude_5h_tokens": 1000,
        "claude_week_tokens": 5000,
        "codex_5h_tokens": 1000,
        "codex_week_tokens": 5000,
    }, fh)
ok(usage.level(est) == "ok" and usage.level(est, tool="claude") == "ok" and usage.level(est, tool="codex") == "ok",
   "both tools below 80% of configured limits -> 'ok'")

high_limits = {
    "claude_5h_tokens": 680,           # 550 / 680 = 80.88% (high)
    "claude_week_tokens": 5000,
    "codex_5h_tokens": 1000,
    "codex_week_tokens": 5000,
}
ok(usage.level(est, limits=high_limits, tool="claude") == "high"
   and usage.level(est, limits=high_limits, tool="codex") == "ok"
   and usage.level(est, limits=high_limits) == "high",
   "claude >= 80% -> claude 'high', codex 'ok', overall 'high'")

# ── 9. Fresh screen numbers (< 30 min) win over estimate; stale (>= 30 min) fall back ──
scr_7996 = usage.record_screen("claude", 79.96, 10.0, now=NOW)
ok(scr_7996["level"] == "ok" and scr_7996["warned"] is False and len(_talk_rows()) == 0,
   "screen reading at 79.96% -> 'ok', no warning")

usage.record_screen("claude", 25, 15, now=NOW, warn=False)
ok(usage.level(est, limits=high_limits, tool="claude", now=NOW + 60) == "ok",
   "fresh low screen reading (25%) overrides high estimate (80.88%) -> 'ok'")
ok(usage.level(est, limits=high_limits, tool="claude", now=NOW + 1799) == "ok",
   "screen reading at 29m59s is still fresh")
ok(usage.level(est, limits=high_limits, tool="claude", now=NOW + 1800) == "high",
   "screen reading at 30m00s is stale -> falls back to high estimate")

usage.record_screen("codex", 86, 40, now=NOW + 2000, warn=False)
ok(usage.level(est, limits={}, tool="codex", now=NOW + 2010) == "high",
   "fresh high screen reading (86%) wins even when config is empty -> 'high'")
ok(usage.level(est, limits={}, tool="codex", now=NOW + 2000 + 1800) == "unknown",
   "once screen reading expires with empty config -> falls back to 'unknown'")

# ── 10. High level enqueues ONE talk topic (source 'reminder', <= 1 per 6h per tool) ──
t_warn = NOW + 5000
res1 = usage.check(now=t_warn, estimate_data=est, limits=high_limits)
rows = _talk_rows()
ok(res1["warned"] == ["claude"] and len(rows) == 1,
   "high claude level enqueues exactly ONE talk topic: %s" % res1["warned"])
ok(rows[0]["source"] == "reminder"
   and rows[0]["topic"] == "Claude Code usage is high (~81%). Check the app before more agent jobs.",
   "claude reminder topic & source match spec: %r" % rows[0]["topic"])

res2 = usage.check(now=t_warn + 3600, estimate_data=est, limits=high_limits)
ok(res2["warned"] == [] and len(_talk_rows()) == 1,
   "second high check within 6 hours does not enqueue again")

scr_codex = usage.record_screen("codex", 50, 92, now=t_warn + 3600)
rows = _talk_rows()
ok(scr_codex["warned"] is True and len(rows) == 2
   and rows[1]["source"] == "reminder"
   and rows[1]["topic"] == "Codex usage is high (~92%). Check the app before more agent jobs.",
   "codex high screen reading enqueues its own reminder independently: %r" % rows[1]["topic"])

res3 = usage.check(now=t_warn + 3660, estimate_data=est, limits=high_limits)
ok(res3["warned"] == [] and len(_talk_rows()) == 2,
   "check() after high record_screen respects 6h cooldown (no duplicate)")

res4 = usage.check(now=t_warn + 6 * 3600, estimate_data=est, limits=high_limits)
ok(res4["warned"] == ["claude"] and len(_talk_rows()) == 3,
   "claude warns again once 6-hour cooldown elapses")

# ── 11. Routine runner minute tick: usage check + 10-min throttle + concurrent single-flight ──
tick_rivia = os.path.join(TMP, "tick_usage_rivia")
os.makedirs(tick_rivia, exist_ok=True)
with open(os.path.join(tick_rivia, "agent_usage.json"), "w", encoding="utf-8") as fh:
    json.dump({
        "claude_5h_tokens": 680,
        "claude_week_tokens": 5000,
        "codex_5h_tokens": 1000,
        "codex_week_tokens": 5000,
    }, fh)

est_calls = []
_orig_estimate = usage.estimate


def _count_estimate(*args, **kwargs):
    est_calls.append(kwargs.get("now") if "now" in kwargs else (args[0] if args else None))
    return _orig_estimate(*args, **kwargs)


t_utick = NOW + 60
with patch.dict(os.environ, RIVIA_DIR=tick_rivia, RIVIA_HOME=tick_rivia), \
        patch.object(body_signals, "temperature", return_value={"temperature": 32.0, "hottest_zone_c": 35.0}), \
        patch.object(usage, "estimate", side_effect=_count_estimate):
    routines.reset_tick_state()
    routines.tick(t_utick)
    routines.tick(t_utick + 60)
    routines.tick(t_utick + 599)
    routines.tick(t_utick + 600)
    tick_rows = _talk_rows()

ok(len(est_calls) == 2,
   "routines.tick() runs full usage estimate at most every 10 minutes (got %d calls across 4 ticks)" % len(est_calls))
ok(len(tick_rows) == 1
   and tick_rows[0]["source"] == "reminder"
   and tick_rows[0]["topic"] == "Claude Code usage is high (~81%). Check the app before more agent jobs.",
   "routines.tick() itself enqueues the high-usage reminder once: %s" % tick_rows)

# Concurrent ticks: two threads tick at the exact same time -> ONLY ONE estimate runs!
conc_rivia = os.path.join(TMP, "conc_tick_rivia")
os.makedirs(conc_rivia, exist_ok=True)
with open(os.path.join(conc_rivia, "agent_usage.json"), "w", encoding="utf-8") as fh:
    json.dump({
        "claude_5h_tokens": 680,
        "claude_week_tokens": 5000,
        "codex_5h_tokens": 1000,
        "codex_week_tokens": 5000,
    }, fh)

conc_calls = []
conc_lock = threading.Lock()
barrier = threading.Barrier(2)


def _slow_estimate(*args, **kwargs):
    with conc_lock:
        conc_calls.append(1)
    time.sleep(0.08)
    return _orig_estimate(*args, **kwargs)


def _run_concurrent_tick():
    barrier.wait(timeout=5)
    routines.tick(t_utick)


with patch.dict(os.environ, RIVIA_DIR=conc_rivia, RIVIA_HOME=conc_rivia), \
        patch.object(body_signals, "temperature", return_value={"temperature": 32.0, "hottest_zone_c": 35.0}), \
        patch.object(usage, "estimate", side_effect=_slow_estimate):
    routines.reset_tick_state()
    t1 = threading.Thread(target=_run_concurrent_tick)
    t2 = threading.Thread(target=_run_concurrent_tick)
    t1.start()
    t2.start()
    t1.join(timeout=10)
    t2.join(timeout=10)
    conc_rows = _talk_rows()

ok(len(conc_calls) == 1,
   "two threads calling routines.tick() concurrently trigger only ONE estimate (got %d)" % len(conc_calls))
ok(len(conc_rows) == 1,
   "two concurrent high-usage ticks enqueue only ONE reminder (got %d)" % len(conc_rows))

# ── 12. Heat (Decision 31): detect & tell only, >= 45 C, 3-hour cooldown (10800 s), never skips work ──
ok(heat.HOT_TEMP_C == 45.0, "heat threshold constant is 45.0 C")
ok(heat.WARN_COOLDOWN_S == 10800, "heat cooldown constant is 10800 s (3 hours, Decision 31)")

_write(os.path.join(POWER_DIR, "temp"), "365\n")
_write(os.path.join(THERMAL_DIR, "thermal_zone0", "temp"), "42000\n")
ok(not heat.is_hot(t_warn, power=POWER_DIR, thermal=THERMAL_DIR), "36.5 C is below 45 C threshold")
hc_cool = heat.check(t_warn, power=POWER_DIR, thermal=THERMAL_DIR)
ok(hc_cool["hot"] is False and hc_cool["warned"] is False and len(_talk_rows()) == 3,
   "cool reading does not enqueue a heat warning")

cool_rivia = os.path.join(TMP, "cool_rivia")
with patch.dict(os.environ, RIVIA_DIR=cool_rivia, RIVIA_HOME=cool_rivia), \
        patch.object(body_signals, "temperature", return_value={"temperature": 33.0, "hottest_zone_c": 36.0}):
    routines.reset_tick_state()
    hc_clean = heat.check(t_warn, power=POWER_DIR, thermal=THERMAL_DIR)
    routines.tick(t_warn)
    ok(hc_clean["hot"] is False and not os.path.exists(routines.db_path()),
       "cool heat.check and idle routines.tick without config never create routines.db")

_write(os.path.join(POWER_DIR, "temp"), "450\n")
ok(heat.is_hot(t_warn, power=POWER_DIR, thermal=THERMAL_DIR), "45.0 C is at threshold -> is_hot True")
hc1 = heat.check(t_warn, power=POWER_DIR, thermal=THERMAL_DIR)
rows = _talk_rows()
ok(hc1["hot"] is True and hc1["warned"] is True and len(rows) == 4,
   "hot tablet (>= 45 C) enqueues one talk topic")
ok(rows[-1]["source"] == "reminder"
   and rows[-1]["topic"] == "The tablet is hot (45 \u00b0C). Just letting you know.",
   "hot reminder topic & source match spec: %r" % rows[-1]["topic"])

_write(os.path.join(POWER_DIR, "temp"), "474\n")
hc2a = heat.check(t_warn + 3600, power=POWER_DIR, thermal=THERMAL_DIR)
hc2b = heat.check(t_warn + 10799, power=POWER_DIR, thermal=THERMAL_DIR)
ok(hc2a["hot"] is True and hc2a["warned"] is False
   and hc2b["hot"] is True and hc2b["warned"] is False and len(_talk_rows()) == 4,
   "hot reminder suppressed within 3 hours (at +1h and +2h59m59s)")

hc3 = heat.check(t_warn + 10800, power=POWER_DIR, thermal=THERMAL_DIR)
rows = _talk_rows()
ok(hc3["hot"] is True and hc3["warned"] is True and len(rows) == 5
   and rows[-1]["topic"] == "The tablet is hot (47 \u00b0C). Just letting you know.",
   "hot reminder enqueues again after 3 hours (10800 s): %r" % rows[-1]["topic"])

missing_power = os.path.join(TMP, "no_power")
_write(os.path.join(THERMAL_DIR, "thermal_zone0", "temp"), "46200\n")
ok(heat.is_hot(t_warn, power=missing_power, thermal=THERMAL_DIR),
   "falls back to /sys/class/thermal zone when battery temp is absent (46.2 C -> hot)")
ok(not heat.is_hot(t_warn, power=missing_power, thermal=os.path.join(TMP, "no_thermal")),
   "unreadable sensors -> is_hot False (never guesses)")

heat.reset_state()
read_calls = []


def _fake_temp(power=body_signals.POWER, thermal=body_signals.THERMAL):
    read_calls.append((power, thermal))
    return {"temperature": 48.0, "hottest_zone_c": 48.0}


t_tick = t_warn + 21600  # 3h past hc3 (t_warn + 10800) so cooldown is open
import rivia_jobs as _jobs  # noqa: E402
job_ticks_while_hot = []


def _spy_jobs_tick(now=None):
    job_ticks_while_hot.append(now)
    return []


with patch.object(body_signals, "temperature", side_effect=_fake_temp), \
        patch.object(_jobs, "tick", side_effect=_spy_jobs_tick), \
        patch.object(subprocess, "Popen", side_effect=AssertionError("no subprocess")) as mock_popen, \
        patch.object(subprocess, "run", side_effect=AssertionError("no subprocess")) as mock_run:
    routines.tick(t_tick)
    routines.tick(t_tick + 30)
    routines.tick(t_tick + 60)
ok(len(read_calls) == 2, "routine tick runs heat check at most once per minute (got %d reads for 3 ticks)" % len(read_calls))
ok(len(job_ticks_while_hot) == 3,
   "heat is detect+tell only: routines.tick() still runs jobs on every tick while hot (got %d/3)" % len(job_ticks_while_hot))
ok(mock_popen.call_count == 0 and mock_run.call_count == 0,
   "zero subprocesses invoked during routine tick heat/usage checks (Popen=%d, run=%d)" % (mock_popen.call_count, mock_run.call_count))
ok(len(_talk_rows()) == 6 and _talk_rows()[-1]["topic"] == "The tablet is hot (48 \u00b0C). Just letting you know.",
   "routine tick enqueued hot warning once with zero subprocesses")

# ── 13. Hub status 'agents' section (numbers/codes only, no secret text) ──
with patch.object(body_signals, "temperature", return_value={"temperature": 33.4, "hottest_zone_c": 38.0}):
    hub_st = admin.status()
agents = hub_st.get("agents")
ok(isinstance(agents, dict) and set(agents) == {"claude", "codex", "heat", "scores"},
   "Hub status includes agents section with claude, codex, heat and scores (T101): %s" % agents)
ok(agents["claude"]["level"] in ("ok", "high", "unknown")
   and agents["codex"]["level"] in ("ok", "high", "unknown")
   and agents["heat"] == {"temperature_c": 33.4, "hot": False, "threshold_c": 45.0},
   "Hub agents section reports per-tool usage levels and heat numbers: %s" % agents)

# ── 14. No message text ever leaks into ANY result or ANY table of temp routines.db ──
db_dumps = {
    "main_routines_db": _dump_all_tables(routines.db_path()),
    "tick_routines_db": _dump_all_tables(os.path.join(tick_rivia, "routines.db")),
    "conc_routines_db": _dump_all_tables(os.path.join(conc_rivia, "routines.db")),
}
ok("talk_queue" in db_dumps["main_routines_db"] and "agent_usage_screen" in db_dumps["main_routines_db"]
   and "meta" in db_dumps["main_routines_db"],
   "full database dump inspected all tables of temp routines.db: %s" % sorted(db_dumps["main_routines_db"]))
all_outputs = json.dumps({
    "est": est,
    "est_huge": est_huge,
    "levels": usage.tool_levels(est, limits=high_limits, now=t_warn),
    "check": res1,
    "hub_usage": usage.hub_status(now=NOW),
    "hub_status": hub_st,
    "db_dumps": db_dumps,
}, default=str)
for secret in (SECRET_CLAUDE, SECRET_CODEX, SECRET_USER, SECRET_HUGE):
    ok(secret not in all_outputs, "secret text %s is completely absent from all outputs and every routines.db table" % secret)

print("\nAGENT USAGE & HEAT PASS" if failed == 0 else "\nAGENT USAGE & HEAT FAIL (%d)" % failed)
sys.exit(1 if failed else 0)
