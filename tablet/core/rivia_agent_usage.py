"""Estimate Claude Code and Codex usage from local logs, apply screen overrides, and warn when high.

Read-only log scanner:
  - Claude Code transcripts: ~/.claude/projects/**/*.jsonl (assistant record["message"]["usage"])
  - Codex session logs:      ~/.codex/sessions/**/*.jsonl (token_count event info token fields)
  - Structural numeric-only reader: never json-decodes or regexes whole records containing message text;
    skips non-usage fields directly and keeps only numeric timestamps and integer token counts.
  - Aggregate read budget (4 MiB total across recent <= 8d regular files, newest first),
    regular-file + O_NONBLOCK open (never blocks on FIFOs), and (path, size, mtime) file cache.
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
from datetime import datetime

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
TICK_ESTIMATE_INTERVAL_S = 10 * 60      # minute tick runs full estimate at most every 10 min
MAX_FILE_CACHE_ENTRIES = 512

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

_DECODER = json.JSONDecoder()
_WS = " \t\r\n"
_DELIM = ",}] \t\r\n"

_CLAUDE_USAGE_KEYS = frozenset({
    "input_tokens",
    "output_tokens",
    "cache_creation_input_tokens",
    "cache_read_input_tokens",
    "cache_tokens",
})
_CODEX_USAGE_KEYS = frozenset({
    "input_tokens",
    "output_tokens",
    "cached_input_tokens",
    "reasoning_output_tokens",
    "total_tokens",
    "cache_creation_input_tokens",
    "cache_read_input_tokens",
})

_CACHE_LOCK = threading.Lock()
# Keyed by (tool, path, size, mtime_ns, read_cap) -> (bytes_read: int, entries: tuple[(ts, tokens), ...])
_FILE_CACHE: dict[tuple[str, str, int, int, int], tuple[int, tuple[tuple[float, int], ...]]] = {}
# Keyed by (db_path, claude_root, codex_root) -> (last_estimate_at: float, estimate_dict: dict)
_TICK_ESTIMATE_CACHE: dict[tuple[str, str, str], tuple[float, dict]] = {}


def reset_state() -> None:
    """Clear in-memory file and tick caches (tests)."""
    with _CACHE_LOCK:
        _FILE_CACHE.clear()
        _TICK_ESTIMATE_CACHE.clear()


def _to_ts(now=None) -> float:
    if now is None:
        return routines._now(None)
    if isinstance(now, str):
        parsed = _parse_ts_str(now)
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


def _parse_ts_str(raw: str) -> float | None:
    s = raw.strip()
    if not s or len(s) < 10:
        return None
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=rtime.TZ)
    ts = float(d.timestamp())
    return ts if math.isfinite(ts) else None


# ---------- Structural numeric-only JSON line reader (never decodes message text) ----------

def _skip_ws(s: str, i: int, n: int) -> int:
    while i < n and s[i] in _WS:
        i += 1
    return i


def _skip_string(s: str, i: int, n: int) -> int:
    if i >= n or s[i] != '"':
        return -1
    i += 1
    while i < n:
        ch = s[i]
        if ch == '"':
            return i + 1
        if ch == "\\":
            i += 2
        else:
            i += 1
    return -1


def _read_short_string(s: str, i: int, n: int, max_len: int = 64) -> tuple[str | None, int]:
    """Read a short JSON string (keys and tiny structural tags only); long strings are skipped without slicing."""
    end = _skip_string(s, i, n)
    if end < 0:
        return None, -1
    if end - i - 2 > max_len:
        return None, end
    raw = s[i + 1:end - 1]
    if "\\" not in raw:
        return raw, end
    try:
        val, dec_end = _DECODER.raw_decode(s, i)
        if isinstance(val, str) and dec_end == end:
            return val, end
    except ValueError:
        pass
    return None, end


def _skip_value(s: str, i: int, n: int) -> int:
    """Skip any JSON value without decoding strings or constructing Python objects."""
    i = _skip_ws(s, i, n)
    if i >= n:
        return -1
    ch = s[i]
    if ch == '"':
        return _skip_string(s, i, n)
    if ch == "{" or ch == "[":
        depth = 1
        i += 1
        while i < n and depth > 0:
            c = s[i]
            if c == '"':
                i = _skip_string(s, i, n)
                if i < 0:
                    return -1
            elif c == "{" or c == "[":
                depth += 1
                i += 1
            elif c == "}" or c == "]":
                depth -= 1
                i += 1
            else:
                i += 1
        return i if depth == 0 else -1
    start = i
    while i < n and s[i] not in _DELIM:
        i += 1
    return i if i > start else -1


def _read_nonneg_int(s: str, i: int, n: int) -> tuple[int | None, int]:
    i = _skip_ws(s, i, n)
    if i >= n:
        return None, -1
    if not s[i].isdigit():
        return None, _skip_value(s, i, n)
    j = i
    while j < n and s[j].isdigit():
        j += 1
    if j < n and s[j] not in _DELIM:
        return None, _skip_value(s, i, n)
    return int(s[i:j]), j


def _read_ts_value(s: str, i: int, n: int) -> tuple[float | None, int]:
    i = _skip_ws(s, i, n)
    if i >= n:
        return None, -1
    if s[i] == '"':
        raw, end = _read_short_string(s, i, n, max_len=64)
        if end < 0:
            return None, -1
        return (_parse_ts_str(raw) if raw is not None else None), end
    if s[i].isdigit():
        end = _skip_value(s, i, n)
        if end < 0:
            return None, -1
        try:
            val = float(s[i:end])
        except ValueError:
            return None, end
        if not math.isfinite(val) or val <= 0:
            return None, end
        if val > 1e11:
            val /= 1000.0
        return val, end
    return None, _skip_value(s, i, n)


def _walk_object(s: str, i: int, n: int, on_field) -> int:
    """Walk immediate key-value pairs of the JSON object at i, skipping unwanted values without decoding them."""
    i = _skip_ws(s, i, n)
    if i >= n or s[i] != "{":
        return -1
    i = _skip_ws(s, i + 1, n)
    if i < n and s[i] == "}":
        return i + 1
    while i < n:
        if s[i] != '"':
            return -1
        key, i = _read_short_string(s, i, n, max_len=64)
        if i < 0:
            return -1
        i = _skip_ws(s, i, n)
        if i >= n or s[i] != ":":
            return -1
        i = _skip_ws(s, i + 1, n)
        if i >= n:
            return -1
        next_i = on_field(key, i)
        if next_i is None:
            i = _skip_value(s, i, n)
        else:
            i = next_i
        if i < 0:
            return -1
        i = _skip_ws(s, i, n)
        if i >= n:
            return -1
        if s[i] == ",":
            i = _skip_ws(s, i + 1, n)
            continue
        if s[i] == "}":
            return i + 1
        return -1
    return -1


def _read_int_dict(s: str, i: int, n: int, allowed_keys: frozenset[str]) -> tuple[dict[str, int] | None, int]:
    """Read ONLY allowed non-negative integer fields from an immediate JSON object; never keeps any string."""
    i = _skip_ws(s, i, n)
    if i >= n or s[i] != "{":
        return None, _skip_value(s, i, n)
    out: dict[str, int] = {}

    def _on_field(key: str | None, val_pos: int) -> int | None:
        if key in allowed_keys:
            num, end = _read_nonneg_int(s, val_pos, n)
            if num is not None:
                out[key] = num
            return end
        return None

    end = _walk_object(s, i, n, _on_field)
    if end < 0:
        return None, -1
    return out, end


def _claude_usage_tokens(usage: dict[str, int]) -> int:
    inp = usage.get("input_tokens", 0)
    out = usage.get("output_tokens", 0)
    cache_create = usage.get("cache_creation_input_tokens", 0)
    cache_read = usage.get("cache_read_input_tokens", 0)
    cache_extra = usage.get("cache_tokens", 0) if (cache_create == 0 and cache_read == 0) else 0
    return inp + out + cache_create + cache_read + cache_extra


def _codex_usage_tokens(usage: dict[str, int]) -> int:
    total = usage.get("total_tokens", 0)
    if total > 0:
        return total
    return (
        usage.get("input_tokens", 0)
        + usage.get("output_tokens", 0)
        + usage.get("cache_creation_input_tokens", 0)
        + usage.get("cache_read_input_tokens", 0)
    )


def _parse_claude_line(line: str) -> tuple[float, int, int | None] | None:
    """Parse one Claude transcript line structurally. Returns (ts, tokens, msg_hash_or_None) or None.
    Never decodes message content or returns any string value; records without valid timestamp are skipped."""
    if '"usage"' not in line:
        return None
    n = len(line)
    ts: float | None = None
    top_type_assistant = False
    top_type_seen = False
    msg_role_assistant = False
    msg_key: int | None = None
    msg_usage: dict[str, int] | None = None
    top_usage: dict[str, int] | None = None

    def _on_message_field(key: str | None, val_pos: int) -> int | None:
        nonlocal msg_role_assistant, msg_key, msg_usage
        if key == "role":
            raw, end = _read_short_string(line, val_pos, n, max_len=24)
            msg_role_assistant = (raw == "assistant")
            return end
        if key == "id":
            raw, end = _read_short_string(line, val_pos, n, max_len=96)
            if raw and raw.startswith("msg_"):
                msg_key = zlib.crc32(raw.encode("utf-8"))
            return end
        if key == "usage":
            u, end = _read_int_dict(line, val_pos, n, _CLAUDE_USAGE_KEYS)
            if u:
                msg_usage = u
            return end
        return None  # skips "content", "text", "thinking", etc. without decoding

    def _on_top_field(key: str | None, val_pos: int) -> int | None:
        nonlocal ts, top_type_assistant, top_type_seen, top_usage
        if key == "type":
            raw, end = _read_short_string(line, val_pos, n, max_len=24)
            top_type_seen = True
            top_type_assistant = (raw == "assistant")
            return end
        if key == "timestamp":
            ts, end = _read_ts_value(line, val_pos, n)
            return end
        if key == "message":
            pos = _skip_ws(line, val_pos, n)
            if pos < n and line[pos] == "{":
                return _walk_object(line, pos, n, _on_message_field)
            return _skip_value(line, pos, n)
        if key == "usage":
            u, end = _read_int_dict(line, val_pos, n, _CLAUDE_USAGE_KEYS)
            if u:
                top_usage = u
            return end
        return None

    end = _walk_object(line, 0, n, _on_top_field)
    if end < 0 or ts is None:
        return None
    if top_type_seen:
        if not top_type_assistant:
            return None
    elif not msg_role_assistant:
        return None
    usage = msg_usage if msg_usage is not None else top_usage
    if not usage:
        return None
    tok = _claude_usage_tokens(usage)
    if tok <= 0:
        return None
    return (ts, tok, msg_key)


def _parse_codex_line(line: str) -> tuple[float, int | None, int | None] | None:
    """Parse one Codex session line structurally. Returns (ts, last_tokens, total_tokens) or None.
    Never decodes message content or returns any string value; records without valid timestamp are skipped."""
    if '"token_count"' not in line:
        return None
    n = len(line)
    ts: float | None = None
    top_type_event_msg = False
    top_type_token_count = False
    payload_type_token_count = False
    payload_last: dict[str, int] | None = None
    payload_total: dict[str, int] | None = None
    top_last: dict[str, int] | None = None
    top_total: dict[str, int] | None = None
    top_usage: dict[str, int] | None = None

    def _make_info_handler(is_payload: bool):
        def _on_info_field(key: str | None, val_pos: int) -> int | None:
            nonlocal payload_last, payload_total, top_last, top_total
            if key == "last_token_usage":
                u, end = _read_int_dict(line, val_pos, n, _CODEX_USAGE_KEYS)
                if u:
                    if is_payload:
                        payload_last = u
                    else:
                        top_last = u
                return end
            if key == "total_token_usage":
                u, end = _read_int_dict(line, val_pos, n, _CODEX_USAGE_KEYS)
                if u:
                    if is_payload:
                        payload_total = u
                    else:
                        top_total = u
                return end
            return None
        return _on_info_field

    def _on_payload_field(key: str | None, val_pos: int) -> int | None:
        nonlocal payload_type_token_count
        if key == "type":
            raw, end = _read_short_string(line, val_pos, n, max_len=24)
            payload_type_token_count = (raw == "token_count")
            return end
        if key == "info":
            pos = _skip_ws(line, val_pos, n)
            if pos < n and line[pos] == "{":
                return _walk_object(line, pos, n, _make_info_handler(True))
            return _skip_value(line, pos, n)
        return None  # skips any message/content fields without decoding

    def _on_top_field(key: str | None, val_pos: int) -> int | None:
        nonlocal ts, top_type_event_msg, top_type_token_count, top_last, top_total, top_usage
        if key == "timestamp":
            ts, end = _read_ts_value(line, val_pos, n)
            return end
        if key == "type":
            raw, end = _read_short_string(line, val_pos, n, max_len=24)
            top_type_event_msg = (raw == "event_msg")
            top_type_token_count = (raw == "token_count")
            return end
        if key == "payload":
            pos = _skip_ws(line, val_pos, n)
            if pos < n and line[pos] == "{":
                return _walk_object(line, pos, n, _on_payload_field)
            return _skip_value(line, pos, n)
        if key == "info":
            pos = _skip_ws(line, val_pos, n)
            if pos < n and line[pos] == "{":
                return _walk_object(line, pos, n, _make_info_handler(False))
            return _skip_value(line, pos, n)
        if key == "last_token_usage":
            u, end = _read_int_dict(line, val_pos, n, _CODEX_USAGE_KEYS)
            if u:
                top_last = u
            return end
        if key == "total_token_usage":
            u, end = _read_int_dict(line, val_pos, n, _CODEX_USAGE_KEYS)
            if u:
                top_total = u
            return end
        if key == "usage":
            u, end = _read_int_dict(line, val_pos, n, _CODEX_USAGE_KEYS)
            if u:
                top_usage = u
            return end
        return None

    end = _walk_object(line, 0, n, _on_top_field)
    if end < 0 or ts is None:
        return None

    if top_type_event_msg and payload_type_token_count:
        last_u, total_u = payload_last, payload_total
    elif top_type_token_count:
        last_u = top_last if top_last is not None else top_usage
        total_u = top_total
    else:
        return None

    last_tok = _codex_usage_tokens(last_u) if last_u else None
    total_tok = _codex_usage_tokens(total_u) if total_u else None
    if last_tok is not None and last_tok <= 0:
        last_tok = None
    if total_tok is not None and total_tok <= 0:
        total_tok = None
    if last_tok is None and total_tok is None:
        return None
    return (ts, last_tok, total_tok)


# ---------- Safe regular-file tail reader & aggregate-budget scanner ----------

def _tail_lines(path: str, max_bytes: int = MAX_TAIL_BYTES) -> tuple[list[str], bool, int]:
    """Read only the tail of a regular file (up to max_bytes), using O_NONBLOCK + fstat(S_ISREG).
    Keeps the first line when the seek lands exactly on a line start (byte before seek offset is '\\n').
    Returns (lines, started_mid_file, bytes_read)."""
    cap = max(0, int(max_bytes))
    if cap <= 0:
        return [], False, 0
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return [], False, 0
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return [], False, 0
        size = int(st.st_size)
        if size <= 0:
            return [], False, 0
        if size > cap:
            seek_offset = size - cap
            started_mid_file = True
            os.lseek(fd, seek_offset - 1, os.SEEK_SET)
            prev_byte = os.read(fd, 1)
            drop_first_partial = (prev_byte != b"\n")
            chunks: list[bytes] = []
            left = cap
            while left > 0:
                chunk = os.read(fd, min(left, 65536))
                if not chunk:
                    break
                chunks.append(chunk)
                left -= len(chunk)
            raw = b"".join(chunks)
        else:
            started_mid_file = False
            drop_first_partial = False
            os.lseek(fd, 0, os.SEEK_SET)
            chunks = []
            left = size
            while left > 0:
                chunk = os.read(fd, min(left, 65536))
                if not chunk:
                    break
                chunks.append(chunk)
                left -= len(chunk)
            raw = b"".join(chunks)
    except OSError:
        return [], False, 0
    finally:
        try:
            os.close(fd)
        except OSError:
            pass

    lines = raw.decode("utf-8", errors="replace").splitlines()
    if drop_first_partial and lines:
        lines = lines[1:]
    return lines, started_mid_file, len(raw)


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


def _parse_claude_file(path: str, read_cap: int) -> tuple[int, tuple[tuple[float, int], ...]]:
    lines, _started_mid, bytes_read = _tail_lines(path, read_cap)
    by_msg_key: dict[int, tuple[float, int]] = {}
    standalone: list[tuple[float, int]] = []
    for line in lines:
        parsed = _parse_claude_line(line)
        if parsed is None:
            continue
        ts, tok, mkey = parsed
        if mkey is not None:
            prev = by_msg_key.get(mkey)
            if prev is None or tok >= prev[1]:
                by_msg_key[mkey] = (ts, tok)
        else:
            standalone.append((ts, tok))
    entries = tuple(list(by_msg_key.values()) + standalone)
    return bytes_read, entries


def _parse_codex_file(path: str, read_cap: int) -> tuple[int, tuple[tuple[float, int], ...]]:
    lines, started_mid, bytes_read = _tail_lines(path, read_cap)
    entries: list[tuple[float, int]] = []
    prev_total: int | None = None
    for line in lines:
        parsed = _parse_codex_line(line)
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
            elif started_mid:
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
    return bytes_read, tuple(entries)


def _read_cached_file(
    tool: str,
    path: str,
    size: int,
    mtime_ns: int,
    read_cap: int,
) -> tuple[int, tuple[tuple[float, int], ...]]:
    """Return (bytes_read, numeric_entries) for one file, using the (path, size, mtime) cache."""
    effective_cap = min(size, read_cap)
    cache_key = (tool, path, size, mtime_ns, effective_cap)
    with _CACHE_LOCK:
        hit = _FILE_CACHE.get(cache_key)
    if hit is not None:
        return hit

    if tool == "claude":
        result = _parse_claude_file(path, read_cap)
    else:
        result = _parse_codex_file(path, read_cap)

    with _CACHE_LOCK:
        if len(_FILE_CACHE) >= MAX_FILE_CACHE_ENTRIES:
            _FILE_CACHE.pop(next(iter(_FILE_CACHE)))
        _FILE_CACHE[cache_key] = result
    return result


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
    Reads newest regular files first within one aggregate byte budget, reusing cached unchanged files."""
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
        read_cap = min(per_file_cap, remaining)
        bytes_read, entries = _read_cached_file(tool, fpath, size, mtime_ns, read_cap)
        remaining -= bytes_read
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
    """Routine-runner minute tick hook: runs full estimate at most every 10 minutes and reuses
    the cached estimate between runs, then evaluates levels and enqueues high-usage reminders."""
    if routines.in_practice_mode():
        return None
    now_ts = _to_ts(now)
    c_root = os.path.expanduser(claude_dir) if claude_dir is not None else claude_projects_dir()
    x_root = os.path.expanduser(codex_dir) if codex_dir is not None else codex_sessions_dir()
    key = (routines.db_path(), c_root, x_root)

    with _CACHE_LOCK:
        cached = _TICK_ESTIMATE_CACHE.get(key)
    if cached is not None and 0 <= (now_ts - cached[0]) < TICK_ESTIMATE_INTERVAL_S:
        est = cached[1]
    else:
        est = estimate(now=now_ts, claude_dir=c_root, codex_dir=x_root)
        with _CACHE_LOCK:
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
