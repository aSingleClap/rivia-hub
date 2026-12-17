"""Estimate Claude Code and Codex usage from local logs, apply screen overrides, and warn when high.

Read-only log scanner:
  - Claude Code transcripts: ~/.claude/projects/**/*.jsonl
    Exact path only: top-level "type" == "assistant" AND record["message"]["usage"] integers.
  - Codex session logs: ~/.codex/sessions/**/*.jsonl
    Exact path only: top-level "type" == "event_msg" AND payload["type"] == "token_count"
    AND payload["info"]["last_token_usage" | "total_token_usage"] integers.
  - Strict bytes-only streaming reader: never .decode()s or str()s whole records, streams tail
    records one line at a time via a generator split only on b"\\n" (never holds a list of lines),
    skips non-usage values directly, rejects >15-digit integer runs, keeps only numeric timestamps/counts.
  - Aggregate read budget (4 MiB total across recent <= 8d regular files, newest first), charging probe bytes
    and partial reads before OSError; regular-file + O_NONBLOCK open (never blocks on FIFOs);
    (path, size, mtime) file cache and single-flight 10-minute tick estimate lock.
  - Limits come only from ~/rivia/agent_usage.json; missing config -> "unknown" (never guesses limits).
  - Fresh screen-reader readings (< 30 min) stored in routines.db win over local log estimates.
  - High usage (>= 80% unrounded of either 5h or week limit) enqueues one talk topic
    (source "reminder", <= 1 / 6h / tool).
"""
import contextlib
import json
import math
import os
import sqlite3
import stat
import threading
import zlib
from datetime import datetime, timedelta, timezone

import rivia_routines as routines
import rivia_time as rtime

TOOLS = ("claude", "codex")
TOOL_LABELS = {"claude": "Claude Code", "codex": "Codex"}

WINDOW_5H_S = 5 * 3600
WINDOW_7D_S = 7 * 86400
RECENT_FILE_DAYS = 8
RECENT_FILE_S = RECENT_FILE_DAYS * 86400
MAX_TAIL_BYTES = 2 * 1024 * 1024        # tail cap per file (2 MiB)
MAX_ESTIMATE_BYTES = 4 * 1024 * 1024    # aggregate read budget across all files per estimate (4 MiB)
_READ_CHUNK_BYTES = 16384               # stream reads in 16 KiB chunks, yielding one line at a time
TICK_ESTIMATE_INTERVAL_S = 10 * 60      # minute tick runs full estimate at most every 10 min
MAX_FILE_CACHE_ENTRIES = 512
MAX_INT_DIGITS = 15                     # reject digit runs > 15 chars (skip record, never raise)

SCREEN_FRESH_S = 30 * 60                # screen-reader numbers win while < 30 min old
HIGH_THRESHOLD_PCT = 80.0
WARN_COOLDOWN_S = 6 * 3600              # at most once per 6 hours per tool
FUTURE_SKEW_S = 60

CONFIG_NAME = "agent_usage.json"
LIMIT_KEYS = (
    "claude_5h_tokens",
    "claude_week_tokens",
    "codex_5h_tokens",
    "codex_week_tokens",
)

SCREEN_SCHEMA = """
create table if not exists agent_usage_screen(
    tool text primary key check(tool in ('claude', 'codex')),
    percent_5h real,
    percent_week real,
    recorded_at real not null
);
"""

_B_QUOTE = ord('"')
_B_BSLASH = ord("\\")
_B_LBRACE = ord("{")
_B_RBRACE = ord("}")
_B_LBRACK = ord("[")
_B_RBRACK = ord("]")
_B_COLON = ord(":")
_B_COMMA = ord(",")
_B_NL = ord("\n")
_B_DASH = ord("-")
_B_PLUS = ord("+")
_B_DOT = ord(".")
_B_ZERO = ord("0")
_B_NINE = ord("9")
_WS_BYTES = frozenset(b" \t\r\n")
_DELIM_BYTES = frozenset(b",}] \t\r\n")

_CLAUDE_USAGE_KEYS = frozenset({
    b"input_tokens",
    b"output_tokens",
    b"cache_creation_input_tokens",
    b"cache_read_input_tokens",
    b"cache_tokens",
})
_CODEX_USAGE_KEYS = frozenset({
    b"input_tokens",
    b"output_tokens",
    b"cached_input_tokens",
    b"reasoning_output_tokens",
    b"total_tokens",
    b"cache_creation_input_tokens",
    b"cache_read_input_tokens",
})

_TICK_LOCK = threading.Lock()
_FILE_CACHE_LOCK = threading.Lock()
# Keyed by (tool, path, size, mtime_ns, started_mid, planned_read) -> (bytes_read: int, entries: tuple[(ts, tokens), ...])
_FILE_CACHE: dict[tuple[str, str, int, int, bool, int], tuple[int, tuple[tuple[float, int], ...]]] = {}
# Keyed by (db_path, claude_root, codex_root) -> (last_estimate_at: float, estimate_dict: dict)
_TICK_ESTIMATE_CACHE: dict[tuple[str, str, str], tuple[float, dict]] = {}


def reset_state() -> None:
    """Clear in-memory file and tick caches (tests)."""
    with _TICK_LOCK, _FILE_CACHE_LOCK:
        _FILE_CACHE.clear()
        _TICK_ESTIMATE_CACHE.clear()


def _to_ts(now=None) -> float:
    if now is None:
        return routines._now(None)
    if isinstance(now, str):
        parsed = _parse_iso_bytes(now.encode("ascii", errors="ignore"))
        if parsed is not None:
            return parsed
    return routines._now(now)


def _pos_int(val) -> int:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return 0
    if not math.isfinite(val) or val <= 0:
        return 0
    return int(val)


def _pos_limit(val) -> float | None:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    v = float(val)
    if not math.isfinite(v) or v <= 0:
        return None
    return v


def _valid_percent(val) -> float | None:
    if val is None:
        return None
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError("percent must be a finite number or None")
    v = float(val)
    if not math.isfinite(v) or v < 0:
        raise ValueError("percent must be >= 0")
    return v


def _is_ascii_digits(raw: bytes) -> bool:
    return bool(raw) and all(_B_ZERO <= ch <= _B_NINE for ch in raw)


def _parse_iso_bytes(raw: bytes) -> float | None:
    """Parse an ISO-8601 timestamp directly from ASCII bytes without .decode() or str()."""
    s = raw.strip(b" \t\r\n")
    length = len(s)
    if length < 10 or length > 64:
        return None
    if not (_is_ascii_digits(s[0:4]) and s[4] == _B_DASH
            and _is_ascii_digits(s[5:7]) and s[7] == _B_DASH
            and _is_ascii_digits(s[8:10])):
        return None
    year = int(s[0:4])
    month = int(s[5:7])
    day = int(s[8:10])
    if length == 10:
        try:
            ts = float(datetime(year, month, day, tzinfo=rtime.TZ).timestamp())
        except (ValueError, OverflowError):
            return None
        return ts if math.isfinite(ts) else None

    if s[10] not in (ord("T"), ord("t"), ord(" ")):
        return None
    if length < 16 or s[13] != _B_COLON or not (_is_ascii_digits(s[11:13]) and _is_ascii_digits(s[14:16])):
        return None
    hour = int(s[11:13])
    minute = int(s[14:16])
    second = 0
    micro = 0
    pos = 16

    if pos < length and s[pos] == _B_COLON:
        if pos + 3 > length or not _is_ascii_digits(s[pos + 1:pos + 3]):
            return None
        second = int(s[pos + 1:pos + 3])
        pos += 3
        if pos < length and s[pos] in (_B_DOT, _B_COMMA):
            pos += 1
            frac_start = pos
            while pos < length and _B_ZERO <= s[pos] <= _B_NINE:
                pos += 1
            if pos == frac_start or pos - frac_start > 15:
                return None
            frac = s[frac_start:pos]
            if len(frac) >= 6:
                micro = int(frac[:6])
            else:
                micro = int(frac + b"0" * (6 - len(frac)))

    if pos == length:
        tz = rtime.TZ
    elif pos == length - 1 and s[pos] in (ord("Z"), ord("z")):
        tz = timezone.utc
    elif s[pos] in (_B_PLUS, _B_DASH):
        sign = 1 if s[pos] == _B_PLUS else -1
        pos += 1
        if pos + 2 > length or not _is_ascii_digits(s[pos:pos + 2]):
            return None
        tz_h = int(s[pos:pos + 2])
        pos += 2
        tz_m = 0
        if pos < length:
            if s[pos] == _B_COLON:
                pos += 1
            if pos + 2 != length or not _is_ascii_digits(s[pos:pos + 2]):
                return None
            tz_m = int(s[pos:pos + 2])
        if tz_h > 23 or tz_m > 59:
            return None
        tz = timezone(timedelta(minutes=sign * (tz_h * 60 + tz_m)))
    else:
        return None

    try:
        ts = float(datetime(year, month, day, hour, minute, second, micro, tzinfo=tz).timestamp())
    except (ValueError, OverflowError):
        return None
    return ts if math.isfinite(ts) else None


# ---------- Strict bytes-only structural JSON reader (never .decode()s records) ----------

def _skip_ws_bytes(b: bytes, i: int, n: int) -> int:
    while i < n and b[i] in _WS_BYTES:
        i += 1
    return i


def _skip_string_bytes(b: bytes, i: int, n: int) -> int:
    """Skip a JSON string literal in bytes without slicing, decoding, or retaining text."""
    if i >= n or b[i] != _B_QUOTE:
        return -1
    i += 1
    while i < n:
        q = b.find(b'"', i)
        if q < 0:
            return -1
        bs = q - 1
        while bs >= i and b[bs] == _B_BSLASH:
            bs -= 1
        if ((q - 1 - bs) & 1) == 0:
            return q + 1
        i = q + 1
    return -1


def _read_short_bytes(b: bytes, i: int, n: int, max_len: int = 64) -> tuple[bytes | None, int]:
    """Read a short unescaped JSON string token as bytes (keys/tags/timestamps only)."""
    end = _skip_string_bytes(b, i, n)
    if end < 0:
        return None, -1
    if end - i - 2 > max_len:
        return None, end
    raw = b[i + 1:end - 1]
    if b"\\" in raw:
        return None, end
    return raw, end


def _skip_value_bytes(b: bytes, i: int, n: int) -> int:
    """Skip any JSON value in bytes without decoding strings or constructing Python objects."""
    i = _skip_ws_bytes(b, i, n)
    if i >= n:
        return -1
    ch = b[i]
    if ch == _B_QUOTE:
        return _skip_string_bytes(b, i, n)
    if ch == _B_LBRACE or ch == _B_LBRACK:
        depth = 1
        i += 1
        while i < n and depth > 0:
            c = b[i]
            if c == _B_QUOTE:
                i = _skip_string_bytes(b, i, n)
                if i < 0:
                    return -1
            elif c == _B_LBRACE or c == _B_LBRACK:
                depth += 1
                i += 1
            elif c == _B_RBRACE or c == _B_RBRACK:
                depth -= 1
                i += 1
            else:
                i += 1
        return i if depth == 0 else -1
    start = i
    while i < n and b[i] not in _DELIM_BYTES:
        i += 1
    return i if i > start else -1


def _read_nonneg_int_bytes(b: bytes, i: int, n: int) -> tuple[int | None, int]:
    """Parse a non-negative JSON integer from bytes. Digit runs > MAX_INT_DIGITS (15) abort the record."""
    i = _skip_ws_bytes(b, i, n)
    if i >= n:
        return None, -1
    if not (_B_ZERO <= b[i] <= _B_NINE):
        return None, _skip_value_bytes(b, i, n)
    j = i
    while j < n and _B_ZERO <= b[j] <= _B_NINE:
        j += 1
        if j - i > MAX_INT_DIGITS:
            return None, -1
    if j < n and b[j] not in _DELIM_BYTES:
        return None, _skip_value_bytes(b, i, n)
    return int(b[i:j]), j


def _read_ts_bytes(b: bytes, i: int, n: int) -> tuple[float | None, int]:
    """Parse a timestamp value directly from bytes (ISO-8601 bytes or bounded epoch digits)."""
    i = _skip_ws_bytes(b, i, n)
    if i >= n:
        return None, -1
    if b[i] == _B_QUOTE:
        raw, end = _read_short_bytes(b, i, n, max_len=64)
        if end < 0:
            return None, -1
        return (_parse_iso_bytes(raw) if raw is not None else None), end
    if _B_ZERO <= b[i] <= _B_NINE:
        j = i
        while j < n and _B_ZERO <= b[j] <= _B_NINE:
            j += 1
            if j - i > MAX_INT_DIGITS:
                return None, -1
        k = j
        if k < n and b[k] == _B_DOT:
            k += 1
            frac_start = k
            while k < n and _B_ZERO <= b[k] <= _B_NINE:
                k += 1
                if k - frac_start > MAX_INT_DIGITS:
                    return None, -1
            if k == frac_start:
                return None, _skip_value_bytes(b, i, n)
        if k < n and b[k] not in _DELIM_BYTES:
            return None, _skip_value_bytes(b, i, n)
        try:
            val = float(b[i:k])
        except ValueError:
            return None, k
        if not math.isfinite(val) or val <= 0:
            return None, k
        if val > 1e11:
            val /= 1000.0
        return val, k
    return None, _skip_value_bytes(b, i, n)


def _walk_object_bytes(b: bytes, i: int, n: int, on_field) -> int:
    """Walk immediate key-value pairs of the JSON object at i in bytes, skipping unwanted values untouched."""
    i = _skip_ws_bytes(b, i, n)
    if i >= n or b[i] != _B_LBRACE:
        return -1
    i = _skip_ws_bytes(b, i + 1, n)
    if i < n and b[i] == _B_RBRACE:
        return i + 1
    while i < n:
        if b[i] != _B_QUOTE:
            return -1
        key, i = _read_short_bytes(b, i, n, max_len=64)
        if i < 0:
            return -1
        i = _skip_ws_bytes(b, i, n)
        if i >= n or b[i] != _B_COLON:
            return -1
        i = _skip_ws_bytes(b, i + 1, n)
        if i >= n:
            return -1
        next_i = on_field(key, i)
        if next_i is None:
            i = _skip_value_bytes(b, i, n)
        else:
            i = next_i
        if i < 0:
            return -1
        i = _skip_ws_bytes(b, i, n)
        if i >= n:
            return -1
        if b[i] == _B_COMMA:
            i = _skip_ws_bytes(b, i + 1, n)
            continue
        if b[i] == _B_RBRACE:
            return i + 1
        return -1
    return -1


def _read_int_dict_bytes(b: bytes, i: int, n: int, allowed_keys: frozenset[bytes]) -> tuple[dict[bytes, int] | None, int]:
    """Read ONLY allowed non-negative integer fields (<= 15 digits) from an immediate JSON object in bytes."""
    i = _skip_ws_bytes(b, i, n)
    if i >= n or b[i] != _B_LBRACE:
        return None, _skip_value_bytes(b, i, n)
    out: dict[bytes, int] = {}

    def _on_field(key: bytes | None, val_pos: int) -> int | None:
        if key in allowed_keys:
            num, end = _read_nonneg_int_bytes(b, val_pos, n)
            if end < 0:
                return -1
            if num is not None:
                out[key] = num
            else:
                out.pop(key, None)
            return end
        return None

    end = _walk_object_bytes(b, i, n, _on_field)
    if end < 0:
        return None, -1
    return out, end


def _claude_usage_tokens(usage: dict[bytes, int]) -> int:
    inp = usage.get(b"input_tokens", 0)
    out = usage.get(b"output_tokens", 0)
    cache_create = usage.get(b"cache_creation_input_tokens", 0)
    cache_read = usage.get(b"cache_read_input_tokens", 0)
    cache_extra = usage.get(b"cache_tokens", 0) if (cache_create == 0 and cache_read == 0) else 0
    return inp + out + cache_create + cache_read + cache_extra


def _codex_usage_tokens(usage: dict[bytes, int]) -> int:
    total = usage.get(b"total_tokens", 0)
    if total > 0:
        return total
    return (
        usage.get(b"input_tokens", 0)
        + usage.get(b"output_tokens", 0)
        + usage.get(b"cache_creation_input_tokens", 0)
        + usage.get(b"cache_read_input_tokens", 0)
    )


def _parse_claude_line(line: bytes) -> tuple[float, int, int | None] | None:
    """Parse one Claude transcript bytes record strictly along:
        top-level "type" == "assistant" AND record["message"]["usage"] (integers).
    No top-level usage, no role-only records, never .decode()s, returns only numeric values."""
    if b'"usage"' not in line or b'"assistant"' not in line:
        return None
    n = len(line)
    ts: float | None = None
    top_type_assistant = False
    msg_key: int | None = None
    msg_usage: dict[bytes, int] | None = None

    def _on_message_field(key: bytes | None, val_pos: int) -> int | None:
        nonlocal msg_key, msg_usage
        if key == b"id":
            raw, end = _read_short_bytes(line, val_pos, n, max_len=96)
            msg_key = zlib.crc32(raw) if (raw is not None and raw.startswith(b"msg_")) else None
            return end
        if key == b"usage":
            u, end = _read_int_dict_bytes(line, val_pos, n, _CLAUDE_USAGE_KEYS)
            if end < 0:
                return -1
            msg_usage = u if u else None
            return end
        return None  # skips "content", "role", "text", "thinking", etc. untouched

    def _on_top_field(key: bytes | None, val_pos: int) -> int | None:
        nonlocal ts, top_type_assistant, msg_key, msg_usage
        if key == b"type":
            raw, end = _read_short_bytes(line, val_pos, n, max_len=24)
            top_type_assistant = (raw == b"assistant")
            return end
        if key == b"timestamp":
            ts, end = _read_ts_bytes(line, val_pos, n)
            return end
        if key == b"message":
            msg_key = None
            msg_usage = None
            pos = _skip_ws_bytes(line, val_pos, n)
            if pos < n and line[pos] == _B_LBRACE:
                return _walk_object_bytes(line, pos, n, _on_message_field)
            return _skip_value_bytes(line, pos, n)
        return None  # skips any top-level "usage" or extra fields untouched

    end = _walk_object_bytes(line, 0, n, _on_top_field)
    if end < 0 or _skip_ws_bytes(line, end, n) != n or ts is None or not top_type_assistant or not msg_usage:
        return None
    tok = _claude_usage_tokens(msg_usage)
    if tok <= 0:
        return None
    return (ts, tok, msg_key)


def _parse_codex_line(line: bytes) -> tuple[float, int | None, int | None] | None:
    """Parse one Codex session bytes record strictly along:
        top-level "type" == "event_msg" AND payload["type"] == "token_count"
        AND payload["info"]["last_token_usage" | "total_token_usage"] (integers).
    No top-level tokens/usage, never .decode()s, returns only numeric values."""
    if b'"token_count"' not in line or b'"event_msg"' not in line:
        return None
    n = len(line)
    ts: float | None = None
    top_type_event_msg = False
    payload_type_token_count = False
    payload_last: dict[bytes, int] | None = None
    payload_total: dict[bytes, int] | None = None

    def _on_info_field(key: bytes | None, val_pos: int) -> int | None:
        nonlocal payload_last, payload_total
        if key == b"last_token_usage":
            u, end = _read_int_dict_bytes(line, val_pos, n, _CODEX_USAGE_KEYS)
            if end < 0:
                return -1
            payload_last = u if u else None
            return end
        if key == b"total_token_usage":
            u, end = _read_int_dict_bytes(line, val_pos, n, _CODEX_USAGE_KEYS)
            if end < 0:
                return -1
            payload_total = u if u else None
            return end
        return None

    def _on_payload_field(key: bytes | None, val_pos: int) -> int | None:
        nonlocal payload_type_token_count, payload_last, payload_total
        if key == b"type":
            raw, end = _read_short_bytes(line, val_pos, n, max_len=24)
            payload_type_token_count = (raw == b"token_count")
            return end
        if key == b"info":
            payload_last = None
            payload_total = None
            pos = _skip_ws_bytes(line, val_pos, n)
            if pos < n and line[pos] == _B_LBRACE:
                return _walk_object_bytes(line, pos, n, _on_info_field)
            return _skip_value_bytes(line, pos, n)
        return None

    def _on_top_field(key: bytes | None, val_pos: int) -> int | None:
        nonlocal ts, top_type_event_msg, payload_type_token_count, payload_last, payload_total
        if key == b"timestamp":
            ts, end = _read_ts_bytes(line, val_pos, n)
            return end
        if key == b"type":
            raw, end = _read_short_bytes(line, val_pos, n, max_len=24)
            top_type_event_msg = (raw == b"event_msg")
            return end
        if key == b"payload":
            payload_type_token_count = False
            payload_last = None
            payload_total = None
            pos = _skip_ws_bytes(line, val_pos, n)
            if pos < n and line[pos] == _B_LBRACE:
                return _walk_object_bytes(line, pos, n, _on_payload_field)
            return _skip_value_bytes(line, pos, n)
        return None  # skips any top-level info/usage/last_token_usage/total_token_usage untouched

    end = _walk_object_bytes(line, 0, n, _on_top_field)
    if end < 0 or _skip_ws_bytes(line, end, n) != n or ts is None or not (top_type_event_msg and payload_type_token_count):
        return None

    last_tok = _codex_usage_tokens(payload_last) if payload_last else None
    total_tok = _codex_usage_tokens(payload_total) if payload_total else None
    if last_tok is not None and last_tok <= 0:
        last_tok = None
    if total_tok is not None and total_tok <= 0:
        total_tok = None
    if last_tok is None and total_tok is None:
        return None
    return (ts, last_tok, total_tok)


# ---------- Safe regular-file bytes tail reader & exact-budget scanner ----------

def _plan_read(size: int, max_tail_bytes: int, max_read_bytes: int) -> tuple[bool, int]:
    """Compute (started_mid_file, total_bytes_to_read) so probe byte + tail NEVER exceed max_read_bytes."""
    cap_tail = max(0, int(max_tail_bytes))
    cap_read = max(0, int(max_read_bytes))
    if size <= 0 or cap_tail <= 0 or cap_read <= 0:
        return False, 0
    if size <= cap_tail and size <= cap_read:
        return False, size
    if cap_read < 2:
        return True, 0
    tail_len = min(cap_tail, cap_read - 1)
    return True, 1 + tail_len


def _tail_lines(
    path: str,
    max_tail_bytes: int = MAX_TAIL_BYTES,
    max_read_bytes: int | None = None,
    *,
    state: dict | None = None,
):
    """Stream tail records of a regular file one line at a time as raw bytes, split strictly on b'\\n'.
    - Never builds or returns a list of records; drops each line before yielding the next.
    - Uses O_NONBLOCK + fstat(S_ISREG), never .decode()s, never uses splitlines().
    - Charges the boundary-probe byte AND every byte actually read before any OSError in state['bytes_read'].
    - Keeps the first line when the seek lands exactly on a line start (probe byte == b'\\n')."""
    meta = state if state is not None else {}
    meta["bytes_read"] = 0
    meta["started_mid_file"] = False
    meta["read_ok"] = False

    cap_tail = max(0, int(max_tail_bytes))
    cap_read = cap_tail + 1 if max_read_bytes is None else max(0, int(max_read_bytes))
    if cap_tail <= 0 or cap_read <= 0:
        meta["read_ok"] = True
        return

    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return

    try:
        try:
            st = os.fstat(fd)
        except OSError:
            return
        if not stat.S_ISREG(st.st_mode):
            return
        size = int(st.st_size)
        started_mid_file, want = _plan_read(size, cap_tail, cap_read)
        meta["started_mid_file"] = started_mid_file
        if want <= 0:
            meta["read_ok"] = True
            return
        seek_pos = (size - want) if started_mid_file else 0
        try:
            os.lseek(fd, seek_pos, os.SEEK_SET)
        except OSError:
            return

        buf = bytearray()
        left = want
        need_probe = started_mid_file
        drop_first_partial = False

        while left > 0:
            try:
                chunk = os.read(fd, min(left, _READ_CHUNK_BYTES))
            except OSError:
                return
            if not chunk:
                break
            meta["bytes_read"] += len(chunk)
            left -= len(chunk)

            if need_probe:
                drop_first_partial = (chunk[0] != _B_NL)
                need_probe = False
                view = chunk[1:]
            else:
                view = chunk
            chunk = b""

            if drop_first_partial:
                nl = view.find(b"\n")
                if nl < 0:
                    view = b""
                    continue
                drop_first_partial = False
                buf.extend(view[nl + 1:])
            else:
                buf.extend(view)
            view = b""

            while True:
                nl = buf.find(b"\n")
                if nl < 0:
                    break
                record = bytes(buf[:nl])
                del buf[:nl + 1]
                if record:
                    yield record
                record = b""

        if buf and not drop_first_partial:
            record = bytes(buf)
            buf.clear()
            yield record
            record = b""
        else:
            buf.clear()
        meta["read_ok"] = True
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def _recent_jsonl_files(root: str, now_ts: float) -> list[tuple[str, float, int, int]]:
    """Regular .jsonl files under root modified within RECENT_FILE_DAYS days: [(path, mtime, mtime_ns, size)].
    Checks lstat + stat.S_ISREG so symlinks and FIFOs are skipped without ever being opened."""
    if not root or not os.path.isdir(root):
        return []
    cutoff = now_ts - RECENT_FILE_S
    found: list[tuple[str, float, int, int]] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if not os.path.islink(os.path.join(dirpath, d)))
        for fn in sorted(filenames):
            if not fn.endswith(".jsonl"):
                continue
            fpath = os.path.join(dirpath, fn)
            try:
                st = os.lstat(fpath)
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            if st.st_mtime < cutoff:
                continue
            found.append((fpath, float(st.st_mtime), int(st.st_mtime_ns), int(st.st_size)))
    return found


def _parse_claude_file(path: str, max_tail_bytes: int, max_read_bytes: int) -> tuple[int, tuple[tuple[float, int], ...], bool]:
    state: dict = {}
    by_msg_key: dict[int, tuple[float, int]] = {}
    standalone: list[tuple[float, int]] = []
    for line in _tail_lines(path, max_tail_bytes, max_read_bytes, state=state):
        parsed = _parse_claude_line(line)
        line = b""
        if parsed is None:
            continue
        ts, tok, mkey = parsed
        if mkey is not None:
            prev = by_msg_key.get(mkey)
            if prev is None or tok >= prev[1]:
                by_msg_key[mkey] = (ts, tok)
        else:
            standalone.append((ts, tok))
    if not state.get("read_ok"):
        return int(state.get("bytes_read", 0)), (), False
    entries = tuple(list(by_msg_key.values()) + standalone)
    return int(state.get("bytes_read", 0)), entries, True


def _parse_codex_file(path: str, max_tail_bytes: int, max_read_bytes: int) -> tuple[int, tuple[tuple[float, int], ...], bool]:
    state: dict = {}
    entries: list[tuple[float, int]] = []
    prev_total: int | None = None
    for line in _tail_lines(path, max_tail_bytes, max_read_bytes, state=state):
        parsed = _parse_codex_line(line)
        line = b""
        if parsed is None:
            continue
        ts, last_tok, total_tok = parsed
        delta = 0
        if total_tok is not None:
            if prev_total is not None and total_tok == prev_total:
                continue
            if last_tok is not None:
                delta = last_tok
            elif prev_total is not None:
                delta = (total_tok - prev_total) if total_tok > prev_total else 0
            elif state.get("started_mid_file"):
                # Truncated tail: first cumulative sample is a baseline only; never count its full total.
                prev_total = total_tok
                continue
            else:
                delta = total_tok
            prev_total = total_tok
        elif last_tok is not None:
            delta = last_tok
        if delta > 0:
            entries.append((ts, delta))
    if not state.get("read_ok"):
        return int(state.get("bytes_read", 0)), (), False
    return int(state.get("bytes_read", 0)), tuple(entries), True


def _read_cached_file(
    tool: str,
    path: str,
    size: int,
    mtime_ns: int,
    max_tail_bytes: int,
    max_read_bytes: int,
) -> tuple[int, tuple[tuple[float, int], ...]]:
    """Return (bytes_read, numeric_entries) for one file, using the (path, size, mtime) cache."""
    started_mid, planned_read = _plan_read(size, max_tail_bytes, max_read_bytes)
    if planned_read <= 0:
        return 0, ()
    cache_key = (tool, path, size, mtime_ns, started_mid, planned_read)
    with _FILE_CACHE_LOCK:
        hit = _FILE_CACHE.get(cache_key)
    if hit is not None:
        return hit

    if tool == "claude":
        bytes_read, entries, read_ok = _parse_claude_file(path, max_tail_bytes, max_read_bytes)
    else:
        bytes_read, entries, read_ok = _parse_codex_file(path, max_tail_bytes, max_read_bytes)

    if read_ok:
        with _FILE_CACHE_LOCK:
            if len(_FILE_CACHE) >= MAX_FILE_CACHE_ENTRIES:
                _FILE_CACHE.pop(next(iter(_FILE_CACHE)))
            _FILE_CACHE[cache_key] = (bytes_read, entries)
    return bytes_read, entries


def claude_projects_dir() -> str:
    override = os.environ.get("RIVIA_CLAUDE_PROJECTS_DIR")
    if override:
        return os.path.expanduser(override)
    return os.path.expanduser("~/.claude/projects")


def codex_sessions_dir() -> str:
    override = os.environ.get("RIVIA_CODEX_SESSIONS_DIR")
    if override:
        return os.path.expanduser(override)
    return os.path.expanduser("~/.codex/sessions")


def config_path() -> str:
    """Path to ~/rivia/agent_usage.json without creating any directory or file."""
    return os.path.join(routines._rivia_root(), CONFIG_NAME)


def load_limits(path: str | None = None) -> dict[str, float]:
    """Read token limits from ~/rivia/agent_usage.json. Missing/unreadable config -> {}."""
    target = os.path.expanduser(path) if path is not None else config_path()
    try:
        with open(target, encoding="utf-8") as fh:
            raw = json.load(fh)
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    out: dict[str, float] = {}
    for key in LIMIT_KEYS:
        val = _pos_limit(raw.get(key))
        if val is not None:
            out[key] = val
    return out


def estimate(
    now=None,
    *,
    claude_dir: str | None = None,
    codex_dir: str | None = None,
    max_tail_bytes: int = MAX_TAIL_BYTES,
    max_total_bytes: int = MAX_ESTIMATE_BYTES,
) -> dict:
    """Estimate recent Claude Code and Codex token and turn usage from local logs (read-only).
    Reads newest regular files first within one exact aggregate byte budget, reusing cached unchanged files."""
    now_ts = _to_ts(now)
    c_root = os.path.expanduser(claude_dir) if claude_dir is not None else claude_projects_dir()
    x_root = os.path.expanduser(codex_dir) if codex_dir is not None else codex_sessions_dir()

    candidates: list[tuple[str, str, float, int, int]] = []
    for fpath, mtime, mtime_ns, size in _recent_jsonl_files(c_root, now_ts):
        candidates.append(("claude", fpath, mtime, mtime_ns, size))
    for fpath, mtime, mtime_ns, size in _recent_jsonl_files(x_root, now_ts):
        candidates.append(("codex", fpath, mtime, mtime_ns, size))
    candidates.sort(key=lambda item: (-item[2], item[1]))

    totals = {
        "claude": {"tokens_5h": 0, "turns_5h": 0, "tokens_7d": 0, "turns_7d": 0},
        "codex": {"tokens_5h": 0, "turns_5h": 0, "tokens_7d": 0, "turns_7d": 0},
    }
    cut_5h = now_ts - WINDOW_5H_S
    cut_7d = now_ts - WINDOW_7D_S
    hi = now_ts + FUTURE_SKEW_S

    remaining = max(0, int(max_total_bytes))
    per_file_cap = max(0, int(max_tail_bytes))

    for tool, fpath, _mtime, mtime_ns, size in candidates:
        if remaining <= 0 or per_file_cap <= 0:
            break
        bytes_read, entries = _read_cached_file(tool, fpath, size, mtime_ns, per_file_cap, remaining)
        remaining = max(0, remaining - bytes_read)
        bucket = totals[tool]
        for ts, tok in entries:
            if ts > hi or ts < cut_7d:
                continue
            bucket["tokens_7d"] += tok
            bucket["turns_7d"] += 1
            if ts >= cut_5h:
                bucket["tokens_5h"] += tok
                bucket["turns_5h"] += 1

    return {
        "claude": totals["claude"],
        "codex": totals["codex"],
        "as_of": now_ts,
    }


# ---------- Screen reader overrides & cooldowns in routines.db ----------

def _read_screen_rows() -> dict[str, dict]:
    """Read stored screen-reader usage rows from routines.db without creating the file."""
    con = routines._open_ro()
    if con is None:
        return {}
    out: dict[str, dict] = {}
    with contextlib.closing(con), contextlib.suppress(sqlite3.OperationalError):
        rows = con.execute(
            "select tool, percent_5h, percent_week, recorded_at from agent_usage_screen"
        ).fetchall()
        for tool, p5, pw, at in rows:
            if tool in TOOLS and isinstance(at, (int, float)):
                out[str(tool)] = {
                    "percent_5h": float(p5) if isinstance(p5, (int, float)) else None,
                    "percent_week": float(pw) if isinstance(pw, (int, float)) else None,
                    "recorded_at": float(at),
                }
    return out


def _fresh_screen(tool: str, now_ts: float, rows: dict[str, dict] | None = None) -> dict | None:
    data = rows if rows is not None else _read_screen_rows()
    rec = data.get(tool)
    if not rec:
        return None
    age = now_ts - rec["recorded_at"]
    if 0 <= age < SCREEN_FRESH_S:
        return rec
    return None


def _warn_meta_key(tool: str) -> str:
    return "agent_usage.warned.%s" % tool


def _maybe_enqueue_warning(tool: str, max_pct: float, now_ts: float, *, con: sqlite3.Connection | None = None) -> bool:
    """Enqueue ONE reminder talk topic for tool if >= 6h since last warning. Compares unrounded max_pct to 80."""
    if tool not in TOOLS or max_pct < HIGH_THRESHOLD_PCT:
        return False
    import rivia_speak as speak

    pct_int = max(0, int(round(max_pct)))
    topic = "%s usage is high (~%d%%). Check the app before more agent jobs." % (TOOL_LABELS[tool], pct_int)
    key = _warn_meta_key(tool)

    own = con is None
    db = con if con is not None else routines._open_rw()
    try:
        if own:
            db.execute(speak.SCHEMA)
            db.execute("begin immediate")
        try:
            row = db.execute("select value from meta where key = ?", (key,)).fetchone()
            if row is not None:
                try:
                    last_at = float(row[0])
                except (TypeError, ValueError):
                    last_at = None
                if last_at is not None and (now_ts - last_at) < WARN_COOLDOWN_S:
                    if own:
                        db.execute("commit")
                    return False
            speak.enqueue(
                topic,
                "%s usage high" % TOOL_LABELS[tool],
                "reminder",
                "agent_usage:%s:%d" % (tool, int(now_ts)),
                now=now_ts,
                con=db,
            )
            db.execute(
                "insert into meta(key, value) values (?, ?) "
                "on conflict(key) do update set value = excluded.value",
                (key, str(now_ts)),
            )
            if own:
                db.execute("commit")
            return True
        except Exception:
            if own:
                db.execute("rollback")
            raise
    finally:
        if own:
            db.close()


def record_screen(tool: str, percent_5h, percent_week, now=None, *, warn: bool = True) -> dict:
    """Store usage-screen reader percentages in routines.db. Fresh (<30 min) readings win over estimates."""
    if tool not in TOOLS:
        raise ValueError("tool must be 'claude' or 'codex'")
    p5 = _valid_percent(percent_5h)
    pw = _valid_percent(percent_week)
    if p5 is None and pw is None:
        raise ValueError("at least one of percent_5h or percent_week must be provided")
    now_ts = _to_ts(now)
    vals = [p for p in (p5, pw) if p is not None]
    max_pct = max(vals)
    lvl = "high" if max_pct >= HIGH_THRESHOLD_PCT else "ok"

    import rivia_speak as speak

    con = routines._open_rw()
    warned = False
    try:
        con.execute(SCREEN_SCHEMA)
        con.execute(speak.SCHEMA)
        con.execute("begin immediate")
        try:
            con.execute(
                "insert into agent_usage_screen(tool, percent_5h, percent_week, recorded_at) "
                "values (?, ?, ?, ?) "
                "on conflict(tool) do update set "
                "percent_5h = excluded.percent_5h, "
                "percent_week = excluded.percent_week, "
                "recorded_at = excluded.recorded_at",
                (tool, p5, pw, now_ts),
            )
            if warn and lvl == "high":
                warned = _maybe_enqueue_warning(tool, max_pct, now_ts, con=con)
            con.execute("commit")
        except Exception:
            con.execute("rollback")
            raise
    finally:
        con.close()

    return {
        "tool": tool,
        "percent_5h": p5,
        "percent_week": pw,
        "recorded_at": now_ts,
        "level": lvl,
        "warned": warned,
    }


# ---------- Level evaluation (pure read-only; unrounded threshold comparison) ----------

def _normalize_limits(limits) -> dict[str, float]:
    if limits is None:
        return load_limits()
    if not isinstance(limits, dict):
        return {}
    out: dict[str, float] = {}
    for key in LIMIT_KEYS:
        val = _pos_limit(limits.get(key))
        if val is not None:
            out[key] = val
    return out


def tool_levels(estimate_data: dict | None, limits=None, *, now=None) -> dict[str, dict]:
    """Per-tool usage level, percentages and source ('screen' | 'estimate' | 'none'). Read-only.
    Compares unrounded percent against HIGH_THRESHOLD_PCT (80.0)."""
    est = estimate_data if isinstance(estimate_data, dict) else {}
    now_ts = _to_ts(now if now is not None else est.get("as_of"))
    lim = _normalize_limits(limits)
    screen_rows = _read_screen_rows()

    out: dict[str, dict] = {}
    for tool in TOOLS:
        scr = _fresh_screen(tool, now_ts, screen_rows)
        if scr is not None:
            p5 = scr["percent_5h"]
            pw = scr["percent_week"]
            source = "screen"
        else:
            tool_est = est.get(tool) if isinstance(est.get(tool), dict) else {}
            l5 = lim.get("%s_5h_tokens" % tool)
            lw = lim.get("%s_week_tokens" % tool)
            p5 = (100.0 * _pos_int(tool_est.get("tokens_5h")) / l5) if l5 is not None else None
            pw = (100.0 * _pos_int(tool_est.get("tokens_7d")) / lw) if lw is not None else None
            source = "estimate" if (p5 is not None or pw is not None) else "none"

        pcts = [p for p in (p5, pw) if p is not None]
        if pcts:
            max_pct = max(pcts)
            lvl = "high" if max_pct >= HIGH_THRESHOLD_PCT else "ok"
        else:
            max_pct = None
            lvl = "unknown"

        out[tool] = {
            "level": lvl,
            "percent_5h": p5,
            "percent_week": pw,
            "max_percent": max_pct,
            "source": source,
        }
    return out


def level(estimate_data: dict | None, limits=None, *, tool: str | None = None, now=None) -> str:
    """Return 'ok', 'high', or 'unknown' overall (or for a single tool when tool='claude'|'codex').
    Missing config (and no fresh screen reading) -> always 'unknown'. Read-only."""
    if tool is not None and tool not in TOOLS:
        raise ValueError("tool must be 'claude' or 'codex'")
    details = tool_levels(estimate_data, limits=limits, now=now)
    if tool is not None:
        return details[tool]["level"]
    lvls = [details[t]["level"] for t in TOOLS]
    if "high" in lvls:
        return "high"
    if "ok" in lvls:
        return "ok"
    return "unknown"


def check(
    now=None,
    *,
    estimate_data: dict | None = None,
    limits=None,
    claude_dir: str | None = None,
    codex_dir: str | None = None,
) -> dict:
    """Estimate usage (if not supplied), evaluate levels, and enqueue high-usage warnings (<= 1 per 6h per tool)."""
    now_ts = _to_ts(now)
    est = estimate_data if isinstance(estimate_data, dict) else estimate(
        now=now_ts, claude_dir=claude_dir, codex_dir=codex_dir,
    )
    details = tool_levels(est, limits=limits, now=now_ts)
    warned: list[str] = []
    for tool in TOOLS:
        info = details[tool]
        if info["level"] == "high" and info["max_percent"] is not None:
            if _maybe_enqueue_warning(tool, info["max_percent"], now_ts):
                warned.append(tool)
    overall = "high" if any(details[t]["level"] == "high" for t in TOOLS) else (
        "ok" if any(details[t]["level"] == "ok" for t in TOOLS) else "unknown"
    )
    return {
        "level": overall,
        "tools": details,
        "estimate": est,
        "warned": warned,
    }


def tick_check(
    now=None,
    *,
    limits=None,
    claude_dir: str | None = None,
    codex_dir: str | None = None,
) -> dict | None:
    """Routine-runner minute tick hook: holds _TICK_LOCK across cache check + estimate() so concurrent
    ticks perform at most one estimate per 10 minutes, then evaluates levels and enqueues reminders."""
    if routines.in_practice_mode():
        return None
    now_ts = _to_ts(now)
    c_root = os.path.expanduser(claude_dir) if claude_dir is not None else claude_projects_dir()
    x_root = os.path.expanduser(codex_dir) if codex_dir is not None else codex_sessions_dir()
    key = (routines.db_path(), c_root, x_root)

    with _TICK_LOCK:
        cached = _TICK_ESTIMATE_CACHE.get(key)
        if cached is not None and 0 <= (now_ts - cached[0]) < TICK_ESTIMATE_INTERVAL_S:
            est = cached[1]
        else:
            est = estimate(now=now_ts, claude_dir=c_root, codex_dir=x_root)
            _TICK_ESTIMATE_CACHE[key] = (now_ts, est)

    return check(now=now_ts, estimate_data=est, limits=limits)


def hub_status(now=None, *, claude_dir: str | None = None, codex_dir: str | None = None) -> dict:
    """Read-only per-tool usage summary (codes and numbers only) for the Hub status 'agents' section."""
    est = estimate(now=now, claude_dir=claude_dir, codex_dir=codex_dir)
    details = tool_levels(est, now=est["as_of"])
    out: dict[str, dict] = {}
    for tool in TOOLS:
        info = details[tool]
        e = est[tool]
        p5 = info["percent_5h"]
        pw = info["percent_week"]
        out[tool] = {
            "level": info["level"],
            "percent_5h": round(p5, 1) if p5 is not None else None,
            "percent_week": round(pw, 1) if pw is not None else None,
            "tokens_5h": e["tokens_5h"],
            "turns_5h": e["turns_5h"],
            "tokens_7d": e["tokens_7d"],
            "turns_7d": e["turns_7d"],
            "source": info["source"],
        }
    return out
