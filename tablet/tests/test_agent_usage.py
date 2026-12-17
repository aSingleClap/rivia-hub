"""Tests for core/rivia_agent_usage.py, body/rivia_heat.py, routine-tick heat hook, and Hub agents section.

Throwaway temp dirs only; never touches real ~/rivia, ~/.claude, ~/.codex, or live code.
    python tests/test_agent_usage.py
"""
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from unittest.mock import patch

import _paths
_paths.add_code_to_path()

TMP = tempfile.mkdtemp(prefix="rivia_agent_usage_")
RIVIA_DIR = os.path.join(TMP, "rivia")
CLAUDE_DIR = os.path.join(TMP, "claude_projects")
CODEX_DIR = os.path.join(TMP, "codex_sessions")
POWER_DIR = os.path.join(TMP, "power")
THERMAL_DIR = os.path.join(TMP, "thermal")

os.environ.update(
    HOME=TMP,
    RIVIA_DIR=RIVIA_DIR,
    RIVIA_HOME=RIVIA_DIR,
    RIVIA_DOTDIR=os.path.join(TMP, "dot"),
    RIVIA_CLAUDE_PROJECTS_DIR=CLAUDE_DIR,
    RIVIA_CODEX_SESSIONS_DIR=CODEX_DIR,
)

import rivia_admin as admin  # noqa: E402
import rivia_agent_usage as usage  # noqa: E402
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


def _write(path: str, text: str, mtime: float | None = None) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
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


NOW = float(datetime(2026, 12, 16, 18, 0, 0, tzinfo=timezone.utc).timestamp())
SECRET_CLAUDE = "SUPER_SECRET_CLAUDE_MESSAGE_9911"
SECRET_CODEX = "SUPER_SECRET_CODEX_PROMPT_8822"
SECRET_USER = "PRIVATE_USER_DIARY_ENTRY_7733"

# ── 1. Sum fake Claude transcripts + Codex sessions across 5h and 7d windows ──
# Claude project 1: normal session with 5h turn (deduped streaming msg_01), 3-day turn, and 8-day turn (outside 7d)
claude_file_1 = os.path.join(CLAUDE_DIR, "project-main", "sess1.jsonl")
_write(
    claude_file_1,
    "\n".join([
        # User line with secret text and an escaped "usage" trap inside the JSON string (must be ignored!)
        json.dumps({
            "type": "user",
            "timestamp": _iso_utc(NOW - 120),
            "message": {
                "role": "user",
                "content": SECRET_USER + ' {"type":"assistant","usage":{"input_tokens":999999,"output_tokens":999999}}',
            },
        }),
        # Streaming chunk 1 for msg_01 (2 hours ago -> in 5h and 7d)
        json.dumps({
            "type": "assistant",
            "timestamp": _iso_utc(NOW - 2 * 3600),
            "message": {
                "id": "msg_01",
                "role": "assistant",
                "content": [{"type": "text", "text": SECRET_CLAUDE}],
                "usage": {"input_tokens": 100, "output_tokens": 20, "cache_creation_input_tokens": 50, "cache_read_input_tokens": 30},
            },
        }),
        # Streaming chunk 2 for same msg_01 with final output_tokens=70 -> total = 100+70+50+30 = 250 (replaces chunk 1)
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
        # Turn 7d + 10s ago -> outside 7d (must be excluded)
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

# Claude old file (mtime 9 days ago -> skipped before reading even if timestamps inside look recent)
claude_old_file = os.path.join(CLAUDE_DIR, "old-project", "ancient.jsonl")
_write(
    claude_old_file,
    json.dumps({
        "type": "assistant",
        "timestamp": _iso_utc(NOW - 10),
        "usage": {"input_tokens": 999999, "output_tokens": 1},
    }) + "\n",
    mtime=NOW - 9 * 86400,
)

# Codex session 1: real rollout format with info=null, two turns in 5h (plus duplicate status refresh), one turn at 3d
codex_file_1 = os.path.join(CODEX_DIR, "2026", "12", "16", "rollout-1.jsonl")
_write(
    codex_file_1,
    "\n".join([
        # Response message line containing secret prompt (must not be parsed or leaked)
        json.dumps({
            "timestamp": _iso_utc(NOW - 3600),
            "type": "response_item",
            "payload": {"role": "user", "content": [{"type": "input_text", "text": SECRET_CODEX}]},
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
        # Turn 2 (1 hour ago -> in 5h and 7d): delta = 300
        json.dumps({
            "timestamp": _iso_utc(NOW - 3600),
            "type": "event_msg",
            "payload": {
                "type": "token_count",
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

est = usage.estimate(NOW)
ok(est["as_of"] == NOW, "estimate returns as_of matching now")
ok(est["claude"] == {"tokens_5h": 550, "turns_5h": 2, "tokens_7d": 1050, "turns_7d": 3},
   "claude sums 5h (250+300=550, 2 turns) and 7d (+500=1050, 3 turns), including rivia-agent-work, skipping >7d & >8d files: %s" % est["claude"])
ok(est["codex"] == {"tokens_5h": 500, "turns_5h": 2, "tokens_7d": 1200, "turns_7d": 3},
   "codex sums 5h (300+200=500, 2 turns) and 7d (+700=1200, 3 turns), deduping unchanged totals: %s" % est["codex"])

# ── 2. Tail huge files (never read whole huge files) ──
tail_dir = os.path.join(TMP, "tail_test")
huge_file = os.path.join(tail_dir, "proj", "huge.jsonl")
early_line = json.dumps({
    "type": "assistant",
    "timestamp": _iso_utc(NOW - 60),
    "usage": {"input_tokens": 88888, "output_tokens": 11111},
}) + "\n"
padding_line = json.dumps({"type": "user", "message": {"role": "user", "content": "x" * 200}}) + "\n"
late_line = json.dumps({
    "type": "assistant",
    "timestamp": _iso_utc(NOW - 30),
    "usage": {"input_tokens": 70, "output_tokens": 30},
}) + "\n"
_write(huge_file, early_line + (padding_line * 40) + late_line, mtime=NOW - 10)
est_tail = usage.estimate(NOW, claude_dir=tail_dir, codex_dir=os.path.join(TMP, "empty_codex"), max_tail_bytes=512)
ok(est_tail["claude"] == {"tokens_5h": 100, "turns_5h": 1, "tokens_7d": 100, "turns_7d": 1},
   "huge file is tailed (only final window read, early prefix skipped): %s" % est_tail["claude"])

# ── 3. Missing config -> always 'unknown' (never guesses limits, never creates routines.db) ──
ok(not os.path.exists(usage.config_path()), "no agent_usage.json exists yet")
ok(usage.level(est) == "unknown", "missing config -> overall level is 'unknown'")
ok(usage.level(est, tool="claude") == "unknown" and usage.level(est, tool="codex") == "unknown",
   "missing config -> both tools are 'unknown'")
ok(not os.path.exists(routines.db_path()), "read-only estimate/level never creates routines.db")

# ── 4. Local config ~/rivia/agent_usage.json controls ok vs high (>= 80%) ──
os.makedirs(RIVIA_DIR, exist_ok=True)
with open(usage.config_path(), "w", encoding="utf-8") as fh:
    json.dump({
        "claude_5h_tokens": 1000,      # 550 / 1000 = 55% (ok)
        "claude_week_tokens": 5000,    # 1050 / 5000 = 21% (ok)
        "codex_5h_tokens": 1000,       # 500 / 1000 = 50% (ok)
        "codex_week_tokens": 5000,     # 1200 / 5000 = 24% (ok)
    }, fh)
ok(usage.level(est) == "ok" and usage.level(est, tool="claude") == "ok" and usage.level(est, tool="codex") == "ok",
   "both tools below 80% of configured limits -> 'ok'")

# Claude hits 80% on 5h limit (550 / 680 = 80.9%)
high_limits = {
    "claude_5h_tokens": 680,
    "claude_week_tokens": 5000,
    "codex_5h_tokens": 1000,
    "codex_week_tokens": 5000,
}
ok(usage.level(est, limits=high_limits, tool="claude") == "high"
   and usage.level(est, limits=high_limits, tool="codex") == "ok"
   and usage.level(est, limits=high_limits) == "high",
   "claude >= 80% -> claude 'high', codex 'ok', overall 'high'")

# ── 5. Fresh screen numbers (< 30 min) win over estimate; stale (>= 30 min) fall back ──
# Low screen reading overrides high estimate for claude
usage.record_screen("claude", 25, 15, now=NOW, warn=False)
ok(usage.level(est, limits=high_limits, tool="claude", now=NOW + 60) == "ok",
   "fresh low screen reading (25%) overrides high estimate (80.9%) -> 'ok'")
ok(usage.level(est, limits=high_limits, tool="claude", now=NOW + 1799) == "ok",
   "screen reading at 29m59s is still fresh")
ok(usage.level(est, limits=high_limits, tool="claude", now=NOW + 1800) == "high",
   "screen reading at 30m00s is stale -> falls back to high estimate")

# High screen reading overrides low estimate (and works even when config is missing!)
usage.record_screen("codex", 86, 40, now=NOW + 2000, warn=False)
ok(usage.level(est, limits={}, tool="codex", now=NOW + 2010) == "high",
   "fresh high screen reading (86%) wins even when config is empty -> 'high'")
ok(usage.level(est, limits={}, tool="codex", now=NOW + 2000 + 1800) == "unknown",
   "once screen reading expires with empty config -> falls back to 'unknown'")

# ── 6. High level enqueues ONE talk topic (source 'reminder', <= 1 per 6h per tool) ──
t_warn = NOW + 5000  # all earlier screen readings are stale
res1 = usage.check(now=t_warn, estimate_data=est, limits=high_limits)
rows = _talk_rows()
ok(res1["warned"] == ["claude"] and len(rows) == 1,
   "high claude level enqueues exactly ONE talk topic: %s" % res1["warned"])
ok(rows[0]["source"] == "reminder"
   and rows[0]["topic"] == "Claude Code usage is high (~81%). Check the app before more agent jobs.",
   "claude reminder topic & source match spec: %r" % rows[0]["topic"])

# Second check 1 hour later -> still in 6h cooldown -> does NOT enqueue again
res2 = usage.check(now=t_warn + 3600, estimate_data=est, limits=high_limits)
ok(res2["warned"] == [] and len(_talk_rows()) == 1,
   "second high check within 6 hours does not enqueue again")

# Fresh high screen reading for codex -> enqueues codex warning independently of claude's cooldown
scr_codex = usage.record_screen("codex", 50, 92, now=t_warn + 3600)
rows = _talk_rows()
ok(scr_codex["warned"] is True and len(rows) == 2
   and rows[1]["source"] == "reminder"
   and rows[1]["topic"] == "Codex usage is high (~92%). Check the app before more agent jobs.",
   "codex high screen reading enqueues its own reminder independently: %r" % rows[1]["topic"])

# Calling check() immediately after record_screen does not double-enqueue codex
res3 = usage.check(now=t_warn + 3660, estimate_data=est, limits=high_limits)
ok(res3["warned"] == [] and len(_talk_rows()) == 2,
   "check() after high record_screen respects 6h cooldown (no duplicate)")

# After 6 hours, claude can warn again
res4 = usage.check(now=t_warn + 6 * 3600, estimate_data=est, limits=high_limits)
ok(res4["warned"] == ["claude"] and len(_talk_rows()) == 3,
   "claude warns again once 6-hour cooldown elapses")

# ── 7. Heat: above/below 45 C, thermal zone fallback, hourly cooldown, routine tick hook ──
ok(heat.HOT_TEMP_C == 45.0, "heat threshold constant is 45.0 C")

# Cool battery (36.5 C) -> not hot, no talk topic
_write(os.path.join(POWER_DIR, "temp"), "365\n")
_write(os.path.join(THERMAL_DIR, "thermal_zone0", "temp"), "42000\n")
ok(not heat.is_hot(t_warn, power=POWER_DIR, thermal=THERMAL_DIR), "36.5 C is below 45 C threshold")
hc_cool = heat.check(t_warn, power=POWER_DIR, thermal=THERMAL_DIR)
ok(hc_cool["hot"] is False and hc_cool["warned"] is False and len(_talk_rows()) == 3,
   "cool reading does not enqueue a heat warning")

# Cool check with fresh RIVIA_DIR must NOT create routines.db
cool_rivia = os.path.join(TMP, "cool_rivia")
with patch.dict(os.environ, RIVIA_DIR=cool_rivia, RIVIA_HOME=cool_rivia):
    hc_clean = heat.check(t_warn, power=POWER_DIR, thermal=THERMAL_DIR)
    ok(hc_clean["hot"] is False and not os.path.exists(routines.db_path()),
       "cool heat.check never creates routines.db")

# Hot battery (45.0 C exact threshold) -> hot, enqueues ONE reminder
_write(os.path.join(POWER_DIR, "temp"), "450\n")
ok(heat.is_hot(t_warn, power=POWER_DIR, thermal=THERMAL_DIR), "45.0 C is at threshold -> is_hot True")
hc1 = heat.check(t_warn, power=POWER_DIR, thermal=THERMAL_DIR)
rows = _talk_rows()
ok(hc1["hot"] is True and hc1["warned"] is True and len(rows) == 4,
   "hot tablet (>= 45 C) enqueues one talk topic")
ok(rows[-1]["source"] == "reminder"
   and rows[-1]["topic"] == "The tablet is hot (45 \u00b0C). I'll go easy on jobs.",
   "hot reminder topic & source match spec: %r" % rows[-1]["topic"])

# Hot again 30 min later (47.4 C) -> cooldown holds (at most once per hour)
_write(os.path.join(POWER_DIR, "temp"), "474\n")
hc2 = heat.check(t_warn + 1800, power=POWER_DIR, thermal=THERMAL_DIR)
ok(hc2["hot"] is True and hc2["warned"] is False and len(_talk_rows()) == 4,
   "hot reminder suppressed within 1 hour")

# Hot again 1 hour later (47.4 C) -> enqueues once more
hc3 = heat.check(t_warn + 3600, power=POWER_DIR, thermal=THERMAL_DIR)
rows = _talk_rows()
ok(hc3["hot"] is True and hc3["warned"] is True and len(rows) == 5
   and rows[-1]["topic"] == "The tablet is hot (47 \u00b0C). I'll go easy on jobs.",
   "hot reminder enqueues again after 1 hour: %r" % rows[-1]["topic"])

# Missing battery sensor falls back to /sys/class/thermal zone
missing_power = os.path.join(TMP, "no_power")
_write(os.path.join(THERMAL_DIR, "thermal_zone0", "temp"), "46200\n")
ok(heat.is_hot(t_warn, power=missing_power, thermal=THERMAL_DIR),
   "falls back to /sys/class/thermal zone when battery temp is absent (46.2 C -> hot)")
ok(not heat.is_hot(t_warn, power=missing_power, thermal=os.path.join(TMP, "no_thermal")),
   "unreadable sensors -> is_hot False (never guesses)")

# Routine runner's minute tick runs heat check at most once per minute and uses no subprocess
heat.reset_state()
read_calls = []


def _fake_temp(power=body_signals.POWER, thermal=body_signals.THERMAL):
    read_calls.append((power, thermal))
    return {"temperature": 48.0, "hottest_zone_c": 48.0}


t_tick = t_warn + 7200
with patch.object(body_signals, "temperature", side_effect=_fake_temp), \
        patch.object(subprocess, "Popen", side_effect=AssertionError("no subprocess")), \
        patch.object(subprocess, "run", side_effect=AssertionError("no subprocess")):
    routines.tick(t_tick)
    routines.tick(t_tick + 30)   # within 60s -> throttled!
    routines.tick(t_tick + 60)   # >= 60s -> runs again (still in 1h warn cooldown)
ok(len(read_calls) == 2, "routine tick runs heat check at most once per minute (got %d reads for 3 ticks)" % len(read_calls))
ok(len(_talk_rows()) == 6 and _talk_rows()[-1]["topic"] == "The tablet is hot (48 \u00b0C). I'll go easy on jobs.",
   "routine tick enqueued hot warning once with zero subprocesses")

# ── 8. Hub status 'agents' section (numbers/codes only, no secret text) ──
with patch.object(body_signals, "temperature", return_value={"temperature": 33.4, "hottest_zone_c": 38.0}):
    hub_st = admin.status()
agents = hub_st.get("agents")
ok(isinstance(agents, dict) and set(agents) == {"claude", "codex", "heat"},
   "Hub status includes agents section with claude, codex, heat: %s" % agents)
ok(agents["claude"]["level"] in ("ok", "high", "unknown")
   and agents["codex"]["level"] in ("ok", "high", "unknown")
   and agents["heat"] == {"temperature_c": 33.4, "hot": False, "threshold_c": 45.0},
   "Hub agents section reports per-tool usage levels and heat numbers: %s" % agents)

# ── 9. No message text ever leaks into any result or database ──
all_outputs = json.dumps({
    "est": est,
    "levels": usage.tool_levels(est, limits=high_limits, now=t_warn),
    "check": res1,
    "hub_usage": usage.hub_status(now=NOW),
    "hub_status": hub_st,
    "talk_queue": _talk_rows(),
})
for secret in (SECRET_CLAUDE, SECRET_CODEX, SECRET_USER):
    ok(secret not in all_outputs, "secret text %s is completely absent from all outputs and talk_queue" % secret)

# Even corrupt JSON inside message content does not stop usage extraction (proves content is never decoded)
corrupt_dir = os.path.join(TMP, "corrupt_content")
_write(
    os.path.join(corrupt_dir, "p", "s.jsonl"),
    '{"type":"assistant","timestamp":"' + _iso_utc(NOW - 10) + '","message":{"role":"assistant","content":UNPARSABLE_SECRET_TEXT,"usage":{"input_tokens":12,"output_tokens":8}}}\n',
    mtime=NOW - 5,
)
est_corrupt = usage.estimate(NOW, claude_dir=corrupt_dir, codex_dir=os.path.join(TMP, "empty_codex2"))
ok(est_corrupt["claude"]["tokens_5h"] == 20 and est_corrupt["claude"]["turns_5h"] == 1
   and "UNPARSABLE_SECRET_TEXT" not in json.dumps(est_corrupt),
   "message content is never decoded; only usage numbers are parsed")

print("\nAGENT USAGE & HEAT PASS" if failed == 0 else "\nAGENT USAGE & HEAT FAIL (%d)" % failed)
sys.exit(1 if failed else 0)
