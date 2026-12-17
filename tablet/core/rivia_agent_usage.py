"""Estimate Claude Code and Codex usage from local logs, apply screen overrides, and warn when high.

Read-only log scanner:
  - Claude Code transcripts: ~/.claude/projects/**/*.jsonl (assistant "usage" fields)
  - Codex session logs:      ~/.codex/sessions/**/*.jsonl (token_count usage fields)
  - Tails only recent files (last 8 days, capped tail read), never reads message text beyond usage numbers.
  - Limits come only from ~/rivia/agent_usage.json; missing config -> "unknown" (never guesses limits).
  - Fresh screen-reader readings (< 30 min) stored in routines.db win over local log estimates.
  - High usage (>= 80% of either 5h or week limit) enqueues one talk topic (source "reminder", <= 1 / 6h / tool).
"""
import contextlib
import json
import math
import os
import re
import sqlite3
from datetime import datetime

import rivia_routines as routines
import rivia_time as rtime

TOOLS = ("claude", "codex")
TOOL_LABELS = {"claude": "Claude Code", "codex": "Codex"}

WINDOW_5H_S = 5 * 3600
WINDOW_7D_S = 7 * 86400
RECENT_FILE_DAYS = 8
RECENT_FILE_S = RECENT_FILE_DAYS * 86400
MAX_TAIL_BYTES = 2 * 1024 * 1024  # tail at most 2 MiB per recent log file

SCREEN_FRESH_S = 30 * 60          # screen-reader numbers win while < 30 min old
HIGH_THRESHOLD_PCT = 80.0
WARN_COOLDOWN_S = 6 * 3600        # at most once per 6 hours per tool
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
# Unescaped JSON key matchers: strings inside JSON message text escape quotes as \",
# so (?<!\\) matches real JSON structure keys without ever parsing message content.
_CLAUDE_ASSISTANT_RE = re.compile(r'(?<!\\)"(?:type|role)"\s*:\s*"assistant"')
_USAGE_KEY_RE = re.compile(r'(?<!\\)"usage"\s*:\s*(\{)')
_LAST_TOKEN_USAGE_RE = re.compile(r'(?<!\\)"last_token_usage"\s*:\s*(\{)')
_TOTAL_TOKEN_USAGE_RE = re.compile(r'(?<!\\)"total_token_usage"\s*:\s*(\{)')
_TOKEN_COUNT_OBJ_RE = re.compile(r'(?<!\\)"token_count"\s*:\s*(\{)')
_TS_STR_RE = re.compile(r'(?<!\\)"timestamp"\s*:\s*"([^"\\]{1,64})"')
_TS_NUM_RE = re.compile(r'(?<!\\)"timestamp"\s*:\s*(\d+(?:\.\d+)?)')
_MSG_ID_RE = re.compile(r'(?<!\\)"id"\s*:\s*"(msg_[A-Za-z0-9_-]{1,80})"')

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
    if not s:
        return None
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if d.tzinfo is None:
            d = d.replace(tzinfo=rtime.TZ)
        return float(d.timestamp())
    except ValueError:
        return None


def _extract_ts(line: str, fallback_ts: float) -> float:
    m = _TS_STR_RE.search(line)
    if m:
        ts = _parse_ts_str(m.group(1))
        if ts is not None:
            return ts
    m_num = _TS_NUM_RE.search(line)
    if m_num:
        try:
            val = float(m_num.group(1))
            if math.isfinite(val):
                if val > 1e11:
                    val /= 1000.0
                return val
        except ValueError:
            pass
    return fallback_ts


def _decode_first_object(line: str, pattern: re.Pattern, required_keys: frozenset[str] | None = None) -> dict | None:
    for match in pattern.finditer(line):
        try:
            obj, _ = _DECODER.raw_decode(line, match.start(1))
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        if required_keys is None or any(k in obj for k in required_keys):
            return obj
    return None


def _tail_lines(path: str, max_bytes: int = MAX_TAIL_BYTES) -> list[str]:
    """Read only the tail of a file (up to max_bytes). Never reads whole huge files."""
    cap = max(1, int(max_bytes))
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            truncated = size > cap
            if truncated:
                fh.seek(size - cap)
            else:
                fh.seek(0)
            raw = fh.read(cap)
    except OSError:
        return []
    lines = raw.decode("utf-8", errors="replace").splitlines()
    if truncated and lines:
        lines = lines[1:]
    return lines


def _recent_jsonl_files(root: str, now_ts: float) -> list[tuple[str, float]]:
    """Regular .jsonl files under root modified within the last RECENT_FILE_DAYS days."""
    if not root or not os.path.isdir(root):
        return []
    cutoff = now_ts - RECENT_FILE_S
    found: list[tuple[str, float]] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if not os.path.islink(os.path.join(dirpath, d)))
        for fn in sorted(filenames):
            if not fn.endswith(".jsonl"):
                continue
            fpath = os.path.join(dirpath, fn)
            if os.path.islink(fpath):
                continue
            try:
                st = os.stat(fpath)
            except OSError:
                continue
            if st.st_mtime < cutoff:
                continue
            found.append((fpath, float(st.st_mtime)))
    return found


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


def _claude_usage_tokens(usage: dict) -> int:
    inp = _pos_int(usage.get("input_tokens"))
    out = _pos_int(usage.get("output_tokens"))
    cache_create = _pos_int(usage.get("cache_creation_input_tokens"))
    cache_read = _pos_int(usage.get("cache_read_input_tokens"))
    cache_extra = _pos_int(usage.get("cache_tokens")) if (cache_create == 0 and cache_read == 0) else 0
    return inp + out + cache_create + cache_read + cache_extra


def _scan_claude(root: str, now_ts: float, max_tail_bytes: int = MAX_TAIL_BYTES) -> dict[str, int]:
    tokens_5h = turns_5h = tokens_7d = turns_7d = 0
    cut_5h = now_ts - WINDOW_5H_S
    cut_7d = now_ts - WINDOW_7D_S
    hi = now_ts + FUTURE_SKEW_S

    for fpath, mtime in _recent_jsonl_files(root, now_ts):
        by_msg_id: dict[str, tuple[float, int]] = {}
        standalone: list[tuple[float, int]] = []
        for line in _tail_lines(fpath, max_tail_bytes):
            if '"usage"' not in line:
                continue
            if not _CLAUDE_ASSISTANT_RE.search(line):
                continue
            usage = _decode_first_object(line, _USAGE_KEY_RE, _CLAUDE_USAGE_KEYS)
            if usage is None:
                continue
            tok = _claude_usage_tokens(usage)
            if tok <= 0:
                continue
            ts = _extract_ts(line, mtime)
            mid_m = _MSG_ID_RE.search(line)
            if mid_m:
                mid = mid_m.group(1)
                prev = by_msg_id.get(mid)
                if prev is None or tok >= prev[1]:
                    by_msg_id[mid] = (ts, tok)
            else:
                standalone.append((ts, tok))

        entries = list(by_msg_id.values()) + standalone
        for ts, tok in entries:
            if ts > hi or ts < cut_7d:
                continue
            tokens_7d += tok
            turns_7d += 1
            if ts >= cut_5h:
                tokens_5h += tok
                turns_5h += 1

    return {
        "tokens_5h": tokens_5h,
        "turns_5h": turns_5h,
        "tokens_7d": tokens_7d,
        "turns_7d": turns_7d,
    }


def _codex_usage_tokens(usage: dict) -> int:
    total = _pos_int(usage.get("total_tokens"))
    if total > 0:
        return total
    inp = _pos_int(usage.get("input_tokens"))
    out = _pos_int(usage.get("output_tokens"))
    cache_create = _pos_int(usage.get("cache_creation_input_tokens"))
    cache_read = _pos_int(usage.get("cache_read_input_tokens"))
    return inp + out + cache_create + cache_read


def _scan_codex(root: str, now_ts: float, max_tail_bytes: int = MAX_TAIL_BYTES) -> dict[str, int]:
    tokens_5h = turns_5h = tokens_7d = turns_7d = 0
    cut_5h = now_ts - WINDOW_5H_S
    cut_7d = now_ts - WINDOW_7D_S
    hi = now_ts + FUTURE_SKEW_S

    for fpath, mtime in _recent_jsonl_files(root, now_ts):
        prev_total: int | None = None
        for line in _tail_lines(fpath, max_tail_bytes):
            if ('"last_token_usage"' not in line
                    and '"total_token_usage"' not in line
                    and '"token_count"' not in line):
                continue
            last_u = _decode_first_object(line, _LAST_TOKEN_USAGE_RE, _CODEX_USAGE_KEYS)
            total_u = _decode_first_object(line, _TOTAL_TOKEN_USAGE_RE, _CODEX_USAGE_KEYS)
            delta = 0
            if total_u is not None:
                cur_total = _codex_usage_tokens(total_u)
                if cur_total <= 0:
                    continue
                if prev_total is not None and cur_total == prev_total:
                    continue
                if last_u is not None:
                    delta = _codex_usage_tokens(last_u)
                elif prev_total is not None and cur_total > prev_total:
                    delta = cur_total - prev_total
                else:
                    delta = cur_total
                prev_total = cur_total
            elif last_u is not None:
                delta = _codex_usage_tokens(last_u)
            else:
                fb = (_decode_first_object(line, _USAGE_KEY_RE, _CODEX_USAGE_KEYS)
                      or _decode_first_object(line, _TOKEN_COUNT_OBJ_RE, _CODEX_USAGE_KEYS))
                if fb is None:
                    continue
                delta = _codex_usage_tokens(fb)

            if delta <= 0:
                continue
            ts = _extract_ts(line, mtime)
            if ts > hi or ts < cut_7d:
                continue
            tokens_7d += delta
            turns_7d += 1
            if ts >= cut_5h:
                tokens_5h += delta
                turns_5h += 1

    return {
        "tokens_5h": tokens_5h,
        "turns_5h": turns_5h,
        "tokens_7d": tokens_7d,
        "turns_7d": turns_7d,
    }


def estimate(
    now=None,
    *,
    claude_dir: str | None = None,
    codex_dir: str | None = None,
    max_tail_bytes: int = MAX_TAIL_BYTES,
) -> dict:
    """Estimate recent Claude Code and Codex token and turn usage from local logs (read-only)."""
    now_ts = _to_ts(now)
    c_root = os.path.expanduser(claude_dir) if claude_dir is not None else claude_projects_dir()
    x_root = os.path.expanduser(codex_dir) if codex_dir is not None else codex_sessions_dir()
    return {
        "claude": _scan_claude(c_root, now_ts, max_tail_bytes=max_tail_bytes),
        "codex": _scan_codex(x_root, now_ts, max_tail_bytes=max_tail_bytes),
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
    """Enqueue ONE reminder talk topic for tool if >= 6h since last warning. Returns True if enqueued."""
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


# ---------- Level evaluation (pure read-only) ----------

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
    """Per-tool usage level, percentages and source ('screen' | 'estimate' | 'none'). Read-only."""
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
            p5 = round(100.0 * _pos_int(tool_est.get("tokens_5h")) / l5, 1) if l5 is not None else None
            pw = round(100.0 * _pos_int(tool_est.get("tokens_7d")) / lw, 1) if lw is not None else None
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


def hub_status(now=None, *, claude_dir: str | None = None, codex_dir: str | None = None) -> dict:
    """Read-only per-tool usage summary (codes and numbers only) for the Hub status 'agents' section."""
    est = estimate(now=now, claude_dir=claude_dir, codex_dir=codex_dir)
    details = tool_levels(est, now=est["as_of"])
    out: dict[str, dict] = {}
    for tool in TOOLS:
        info = details[tool]
        e = est[tool]
        out[tool] = {
            "level": info["level"],
            "percent_5h": info["percent_5h"],
            "percent_week": info["percent_week"],
            "tokens_5h": e["tokens_5h"],
            "turns_5h": e["turns_5h"],
            "tokens_7d": e["tokens_7d"],
            "turns_7d": e["turns_7d"],
            "source": info["source"],
        }
    return out
