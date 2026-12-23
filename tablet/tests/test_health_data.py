"""Wishlist 41: private daily health data from Health Connect (tablet side).

Covers:
  1. Switch off by default; turning off stops everything without creating health.db.
  2. Wrong door & HTTP auth / methods / body limit / malformed JSON.
  3. Impossible values refused (all metrics, extra fields, >31 days, batch atomicity,
     huge ints / out-of-range epochs -> plain 400 with fixed text, no value/year/Python text).
  4. Duplicates and out-of-order days (replace semantics, in-batch dedup, exercise dedup).
  5. Sleep past midnight, exact-midnight end -> new day, main sleep >=2h vs naps, multi-session.
  6. Fixed Health Connect exercise types (unknown -> "workout") & finished-only workouts.
  7. Medians with gaps (<7 days refused, >=7 days with gaps, even counts, 14-day window).
  8. Turn context line rules at every edge (sleep +-90m, steps after 6 PM, finished workout <=3h,
     combined one line, Requirement 5 instructions, preview vs record, told_today).
  9. Day boundary (NY midnight, no future day at 23:58), offset-required timestamps, 2-min slack, DST.
  10. Private chat (mandatory private arg, None fails closed, records nothing).
  11. my_health(days up to 30): signature is only (days), read-only, validation, switch gate, usuals.
  12. In-flight pause tests: switch-off and delete mid-read / mid-sync leave nothing returned/stored/recreated.
  13. 90-day retention, standalone prune(now) without sync, and Delete health data.
  14. Backup (rivia_gcal + compressed tar.gz inspection) and installer (rivia-install.sh) skip
      ~/rivia/context/health.db and its -wal, -shm, -journal sidecars.
  15. Emotion / body signals / mood / talk queue identical with and without health data.
  16. No health numbers in any log, error message, stdout, stderr, or calls table.

Throwaway temp paths set for the whole run; never touches ~/rivia, ~/.rivia or live code.
    python tests/test_health_data.py
"""
import ast
import base64
from contextlib import closing, contextmanager, redirect_stderr, redirect_stdout
from datetime import date, datetime, timedelta
import hashlib
import inspect
import io
import json
import logging
import os
from pathlib import Path
import re
import secrets
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import threading
from unittest.mock import patch

# Capture real home BEFORE redirecting HOME to temp dir (read-only lookup for rivia-install.sh only).
_REAL_HOME = os.path.expanduser("~")

TMP = tempfile.TemporaryDirectory()
HOME = Path(TMP.name)
DATA = HOME / "rivia"
DOT = HOME / ".rivia"
DOT.mkdir(mode=0o700)
_salt = secrets.token_bytes(16)

os.environ.update(
    HOME=str(HOME),
    RIVIA_HOME=str(DATA),
    RIVIA_DIR=str(DATA),
    RIVIA_DOTDIR=str(DOT),
    RIVIA_DB=str(HOME / "auth.db"),
    RIVIA_ADMIN_TOKEN_PATH=str(DOT / "admin_token"),
    RIVIA_GOOGLE_TOKEN_PATH=str(DOT / "google_token.json"),
    RIVIA_GOOGLE_CLIENT_ID="test-client-id",
    RIVIA_GOOGLE_CLIENT_SECRET="test-client-secret",
    RIVIA_ISSUER="https://mcp.rivia.observer",
    RIVIA_JWT_KEY=secrets.token_hex(32),
    RIVIA_PASS_HASH=_salt.hex() + "$" + hashlib.scrypt(b"x" * 16, salt=_salt, n=2**14, r=8, p=1).hex(),
    RIVIA_TOTP_SECRET=base64.b32encode(secrets.token_bytes(20)).decode().rstrip("="),
    RIVIA_SIGNIN_CHECK="0",
    RIVIA_BODY_COLLECTOR="0",
    RIVIA_DREAM="0",
    RIVIA_CODE_DIR=str(HOME / "code"),
    RIVIA_CLOUDFLARED_DIR=str(HOME / "cloudflared"),
    RIVIA_APP_DIR=str(HOME / "app-src"),
    RIVIA_BIN_DIR=str(HOME / "bin"),
    RIVIA_EMBED_MODEL=str(HOME / "models" / "embed.gguf"),
)
os.environ.pop("RIVIA_CONNECTORS_DIR", None)
os.environ.pop("RIVIA_APPS_DIR", None)

import _paths

_paths.add_code_to_path()

from starlette.testclient import TestClient

import rivia_auth as auth
import rivia_body_collect as body_collect
import rivia_emotion as emo
import rivia_gcal as gcal
import rivia_health_data as hd
import rivia_health_data_app as hd_app
import rivia_inject as inject
import rivia_server as server
import rivia_speak as speak
import rivia_time as rtime
import rivia_toggles as toggles
import rivia_tools as tools

COUNT = {"n": 0}
_ORIG_NOW_TS = hd._now_ts


def ok(cond, label):
    assert cond, label
    COUNT["n"] += 1
    print("  ok ·", label)


def rejects(exc_type, fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except exc_type:
        return
    raise AssertionError("expected %s from %s" % (exc_type.__name__, fn.__name__))


def dropped(fn, *args, **kwargs):
    """T215: an impossible piece is no longer a refused sync: it is dropped and counted ("dropped" >= 1)."""
    try:
        res = fn(*args, **kwargs)
    except ValueError:
        return
    assert res["dropped"] >= 1, "expected a dropped piece, got %r" % (res,)


def ny(y, m, d, hh=12, mm=0, ss=0, fold=0):
    return datetime(y, m, d, hh, mm, ss, fold=fold, tzinfo=rtime.TZ)


@contextmanager
def at_time(when):
    ts = _ORIG_NOW_TS(when)
    with patch.object(hd, "_now_ts", side_effect=lambda n=None: ts if n is None else _ORIG_NOW_TS(n)):
        yield ts


def my_health_at(when, days=7):
    with at_time(when):
        return hd.my_health(days)


def make_day(d_str, *, steps=8000, sleep_min=420, resting_hr=60, avg_hr=76,
             sleep_start=None, sleep_end=None, stages=None, sessions=None,
             exercises=None, omit_sleep=False):
    rec = {"day": d_str}
    if steps is not None:
        rec["steps"] = steps
    if not omit_sleep and sleep_min is not None:
        sl = {"minutes": sleep_min}
        if sleep_start is not None:
            sl["start"] = sleep_start
        if sleep_end is not None:
            sl["end"] = sleep_end
        if stages is not None:
            sl["stages"] = stages
        if sessions is not None:
            sl["sessions"] = sessions
        rec["sleep"] = sl
    if resting_hr is not None:
        rec["resting_hr"] = resting_hr
    if avg_hr is not None:
        rec["avg_hr"] = avg_hr
    if exercises is not None:
        rec["exercises"] = exercises
    return rec


HEALTH_DB = DATA / "context" / "health.db"
ok(Path(hd.db_path()) == HEALTH_DB, "health.db path is ~/rivia/context/health.db")

# =========================================================================
print("1. Switch off by default; signatures (f); turning off stops everything")
# =========================================================================
ok(hd.is_on() is False, "health.data.on is OFF by default")
ok(list(inspect.signature(hd.my_health).parameters) == ["days"],
   "my_health signature takes only days (no now)")
cl_sig = inspect.signature(hd.context_line)
ok(cl_sig.parameters["private"].default is inspect.Parameter.empty,
   "context_line has no default for private")

now_dec22 = ny(2026, 12, 22, 10, 0)
rejects(TypeError, hd.context_line, now_dec22)
res_off = hd.ingest_days([make_day("2026-12-22")], door=hd.DOOR, now=now_dec22)
ok(res_off["ok"] is True and res_off["on"] is False and res_off["stored"] == 0 and res_off["dropped"] == 1,
   "ingest drops days cleanly while switch is off")
ok(not HEALTH_DB.exists(), "switch off never creates health.db")
ok(hd.context_line(now_dec22, private=False) == "", "context_line returns '' when switch is off")
mh_off = my_health_at(now_dec22, 7)
ok(mh_off["ok"] is False and mh_off["code"] == "switched_off", "my_health returns switched_off when off")
scr_off = hd.screen(door=hd.DOOR, now=now_dec22)
ok(scr_off["ok"] is True and scr_off["on"] is False and scr_off["switch"] == "health.data.on"
   and scr_off["has_data"] is False and scr_off["days"] == [] and scr_off["last_day"] is None
   and scr_off["told_today"] is None, "screen shows off state with no data")

# =========================================================================
print("2. Wrong door, auth, methods, and body size guard")
# =========================================================================
switch_state = {"on": True}
fake_runs = lambda sid: switch_state["on"] if sid == hd.SWITCH_ID else False

with patch.object(toggles, "runs", side_effect=fake_runs):
    for bad_door in ("rivia", "app", "admin", "code", "", None):
        rejects(PermissionError, hd.ingest_days, [], door=bad_door, now=now_dec22)
        rejects(PermissionError, hd.delete_all, door=bad_door)
        rejects(PermissionError, hd.screen, door=bad_door, now=now_dec22)
        ok(hd_app.handle_get(door=bad_door, now=now_dec22)[0] == 403, "handle_get refuses door %r" % (bad_door,))
        ok(hd_app.handle_post({"days": []}, door=bad_door, now=now_dec22)[0] == 403,
           "handle_post refuses door %r" % (bad_door,))
    ok(not HEALTH_DB.exists(), "wrong doors never create health.db")

    app_tok = {"Authorization": "Bearer " + auth.mint_door_token("app", 1)["token"]}
    admin_tok = {"Authorization": "Bearer " + auth.mint_door_token("admin", 1)["token"]}
    with TestClient(auth.build_app(extra_routes=hd_app.routes())) as client:
        for path, method in ((hd_app.SCREEN_PATH, client.get), (hd_app.SETTINGS_PATH, client.post)):
            ok(method(path).status_code == 401, "%s without token -> 401" % path)
            ok(method(path, headers=admin_tok).status_code == 403, "%s with admin token -> 403" % path)
        for wrong_path, tok in (
            ("/rivia/v1/screens/health", app_tok),
            ("/rivia/v1/settings/health", app_tok),
            ("/hub/v1/screens/health", admin_tok),
            ("/hub/v1/settings/health", admin_tok),
        ):
            ok(client.get(wrong_path, headers=tok).status_code == 404, "%s -> 404" % wrong_path)
            ok(client.post(wrong_path, headers=tok, json={}).status_code == 404, "POST %s -> 404" % wrong_path)
        ok(client.post(hd_app.SCREEN_PATH, headers=app_tok, json={}).status_code == 405,
           "POST screens/health -> 405")
        ok(client.get(hd_app.SETTINGS_PATH, headers=app_tok).status_code == 405,
           "GET settings/health -> 405")
        ok(client.delete(hd_app.SETTINGS_PATH, headers=app_tok).status_code == 405,
           "DELETE settings/health -> 405")
        ok(client.post(hd_app.SETTINGS_PATH, headers=app_tok, content="{").status_code == 400,
           "malformed JSON -> 400")
        ok(client.post(hd_app.SETTINGS_PATH, headers=app_tok,
                       content='{"days":[{"day":"2026-12-22","resting_hr":NaN}]}').status_code == 400,
           "NaN in JSON -> 400")
        huge = b'{"days":[]}' + b" " * (hd_app.MAX_BODY_BYTES + 10)
        ok(client.post(hd_app.SETTINGS_PATH, headers=app_tok, content=huge).status_code == 413,
           "body over 64 KB -> 413")

# =========================================================================
print("3. Impossible values, huge numbers (d), and batch atomicity")
# =========================================================================
with patch.object(toggles, "runs", side_effect=fake_runs):
    bad_batches = [
        # > 31 days
        [make_day((date(2026, 12, 22) - timedelta(days=i)).isoformat()) for i in range(32)],
        # unknown day fields
        [{"day": "2026-12-22", "weight": 80}],
        [{"day": "2026-12-22", "notes": "felt tired"}],
        [{"day": "2026-12-22", "raw_samples": [72, 74]}],
        [{"day": "2026-12-22", "calories": 2100}],
        [{"day": "2026-12-22", "blood_pressure": "120/80"}],
        # bad dates
        [{"day": "2026-02-30"}],
        [{"day": "2026-13-01"}],
        [{"day": "2019-12-31"}],
        [{"day": "2026-12-25"}],
        [{"day": 20261222}],
        # bad steps
        [{"day": "2026-12-22", "steps": -1}],
        [{"day": "2026-12-22", "steps": 200001}],
        [{"day": "2026-12-22", "steps": True}],
        [{"day": "2026-12-22", "steps": 1234.5}],
        # bad sleep
        [{"day": "2026-12-22", "sleep": {"minutes": 0}}],
        [{"day": "2026-12-22", "sleep": {"minutes": -30}}],
        [{"day": "2026-12-22", "sleep": {"minutes": 1441}}],
        [{"day": "2026-12-22", "sleep": {"minutes": True}}],
        [{"day": "2026-12-22", "sleep": {"minutes": 400, "notes": "woke up"}}],
        [{"day": "2026-12-22", "sleep": {"minutes": 400, "start": "2026-12-22T01:00:00-05:00"}}],
        [{"day": "2026-12-22", "sleep": {"minutes": 400, "start": "2026-12-22", "end": "2026-12-22"}}],
        [{"day": "2026-12-22", "sleep": {"minutes": 60, "start": "2026-12-22T07:00:00-05:00",
                                         "end": "2026-12-22T06:00:00-05:00"}}],
        [{"day": "2026-12-22", "sleep": {"minutes": 420, "start": "2026-12-22T01:00:00-05:00",
                                         "end": "2026-12-22T05:00:00-05:00"}}],
        [{"day": "2026-12-22", "sleep": {"minutes": 420, "start": "2026-12-19T23:00:00-05:00",
                                         "end": "2026-12-20T06:00:00-05:00"}}],
        [{"day": "2026-12-22", "sleep": {"minutes": 420, "start": "2026-12-22T08:00:00-05:00",
                                         "end": "2026-12-22T15:00:00-05:00"}}],
        [{"day": "2026-12-22", "sleep": {"minutes": 400, "stages": {"snoring": 30}}}],
        [{"day": "2026-12-22", "sleep": {"minutes": 400, "stages": {"deep": -5}}}],
        [{"day": "2026-12-22", "sleep": {"minutes": 400, "stages": {"deep": 300, "light": 200}}}],
        # bad heart rates
        [{"day": "2026-12-22", "resting_hr": 24}],
        [{"day": "2026-12-22", "resting_hr": 221}],
        [{"day": "2026-12-22", "resting_hr": True}],
        [{"day": "2026-12-22", "resting_hr": float("nan")}],
        [{"day": "2026-12-22", "avg_hr": 24}],
        [{"day": "2026-12-22", "avg_hr": 241}],
        [{"day": "2026-12-22", "avg_hr": float("inf")}],
        # bad exercises
        [{"day": "2026-12-22", "exercises": [{"type": "running", "start": "2026-12-22T07:00:00-05:00",
                                              "minutes": 30, "notes": "fast"}]}],
        [{"day": "2026-12-22", "exercises": [{"type": "", "start": "2026-12-22T07:00:00-05:00", "minutes": 30}]}],
        [{"day": "2026-12-22", "exercises": [{"type": "running", "start": "2026-12-22T07:00:00-05:00", "minutes": 0}]}],
        [{"day": "2026-12-22", "exercises": [{"type": "running", "start": "2026-12-22T07:00:00-05:00", "minutes": 1441}]}],
        [{"day": "2026-12-22", "exercises": [{"type": "running", "start": "2026-12-22T12:00:00-05:00", "minutes": 30}]}],
        [{"day": "2026-12-22", "exercises": [{"type": "running", "start": "2026-12-22T09:30:00-05:00", "minutes": 120}]}],
        [{"day": "2026-12-22", "exercises": [{"type": "running", "start": "2026-12-20T07:00:00-05:00", "minutes": 30}]}],
        [{"day": "2026-12-22", "exercises": [{"type": "running", "start": "2026-12-22T07:00:00-05:00", "minutes": 800},
                                             {"type": "walking", "start": "2026-12-22T08:00:00-05:00", "minutes": 700}]}],
        # batch atomicity
        [make_day("2026-12-21", steps=7000), {"day": "2026-12-22", "steps": -5}],
    ]
    for batch in bad_batches:
        # T215: one odd day no longer throws the whole sync away: the impossible piece is dropped and counted, the rest kept.
        try:
            res = hd.ingest_days(batch, door=hd.DOOR, now=now_dec22)
        except ValueError:
            continue
        ok(res["dropped"] >= 1, "impossible piece dropped and counted: %s" % (res,))
        hd.delete_all(door=hd.DOOR)
    ok(not HEALTH_DB.exists(), "no impossible piece is stored")

    # (d) Huge integers & out-of-range epochs -> plain 400 with fixed text, no value/year/Python text
    huge_int = 10**400
    huge_epoch = 10**16  # would yield year 316887385 in naive fromtimestamp
    huge_cases = [
        {"days": [{"day": "2026-12-22", "resting_hr": huge_int}]},
        {"days": [{"day": "2026-12-22", "avg_hr": huge_int}]},
        {"days": [{"day": "2026-12-22", "steps": huge_int}]},
        {"days": [{"day": "2026-12-22", "sleep": {"minutes": huge_int}}]},
        {"days": [{"day": "2026-12-22", "sleep": {"minutes": 420, "start": huge_int, "end": huge_int + 60}}]},
        {"days": [{"day": "2026-12-22", "exercises": [{"type": "running", "start": huge_int, "minutes": 30}]}]},
        {"days": [{"day": "2026-12-22", "exercises": [{"type": "running", "start": huge_epoch, "minutes": 30}]}]},
        {"days": [{"day": "2026-12-22", "exercises": [{"type": "running", "start": 253402300800, "minutes": 30}]}]},
    ]
    for case in huge_cases:
        st, body = hd_app.handle_post(case, door=hd.DOOR, now=now_dec22)
        err_msg = body.get("error", "")
        ok((st == 400 and body.get("code") == "bad_request") or (st == 200 and body.get("dropped", 0) >= 1),
           "huge numeric input is a plain 400, or the odd piece is dropped and counted (%r)" % err_msg)
        hd.delete_all(door=hd.DOOR)
        for leak in ("OverflowError", "ValueError", "year", "316887", "10000", "9999", "too large"):
            ok(leak.lower() not in err_msg.lower(), "400 text leaks no Python/year text (%r in %r)" % (leak, err_msg))

    # Over-4300-digit JSON integer over real HTTP -> plain 400 without Python int-limit text
    app_tok = {"Authorization": "Bearer " + auth.mint_door_token("app", 1)["token"]}
    with TestClient(auth.build_app(extra_routes=hd_app.routes())) as client:
        raw_5000 = ('{"days":[{"day":"2026-12-22","steps":' + "9" * 5000 + "}]}").encode()
        resp_5000 = client.post(hd_app.SETTINGS_PATH, headers=app_tok, content=raw_5000)
        ok(resp_5000.status_code == 400 and "4300" not in resp_5000.text and "9999" not in resp_5000.text,
           "5000-digit integer JSON returns plain 400 without Python error text")

    for bad_body in ([], {}, {"action": "delete", "extra": 1}, {"action": "clear"}, {"days": [], "extra": 1}):
        st, _ = hd_app.handle_post(bad_body, door=hd.DOOR, now=now_dec22)
        ok(st == 400, "bad settings body refused: %r" % (bad_body,))

# =========================================================================
print("4. Duplicates, out-of-order days, replace semantics, and 31-day cap")
# =========================================================================
with patch.object(toggles, "runs", side_effect=fake_runs):
    batch_31 = [make_day((date(2026, 12, 22) - timedelta(days=i)).isoformat(), steps=7000 + i) for i in range(31)]
    r31 = hd.ingest_days(batch_31, door=hd.DOOR, now=now_dec22)
    ok(r31["stored"] == 31 and r31["last_day"] == "2026-12-22", "31 days in one call succeeds")
    scr_14 = hd.screen(door=hd.DOOR, now=now_dec22)
    ok(len(scr_14["days"]) == 14 and scr_14["days"][0]["day"] == "2026-12-22"
       and scr_14["days"][-1]["day"] == "2026-12-09" and scr_14["last_day"] == "2026-12-22",
       "GET /phone/v1/screens/health returns the last 14 days and last_day")
    hd.delete_all(door=hd.DOOR)
    mh_empty = my_health_at(now_dec22, 7)
    ok(mh_empty["ok"] is True and mh_empty["days"] == [] and not HEALTH_DB.exists(),
       "my_health with missing DB returns empty list and never creates health.db")

    ex_dup = {"type": "running", "start": "2026-12-20T08:00:00-05:00", "minutes": 35}
    r_oo = hd.ingest_days([
        make_day("2026-12-22", steps=6000),
        make_day("2026-12-20", steps=5000, exercises=[ex_dup, ex_dup]),
        make_day("2026-12-21", steps=7500),
        make_day("2026-12-20", steps=9200, exercises=[ex_dup, ex_dup]),
    ], door=hd.DOOR, now=now_dec22)
    ok(r_oo["stored"] == 3 and r_oo["last_day"] == "2026-12-22", "out-of-order + in-batch duplicate stored cleanly")
    mh = my_health_at(now_dec22, 10)
    ok([d["day"] for d in mh["days"]] == ["2026-12-22", "2026-12-21", "2026-12-20"],
       "days returned newest first regardless of arrival order")
    d20 = mh["days"][2]
    ok(d20["steps"] == 9200 and len(d20["exercises"]) == 1, "in-batch duplicate replaced and duplicate exercise deduped")

    hd.ingest_days([make_day("2026-12-20", steps=8100, exercises=[])], door=hd.DOOR, now=now_dec22)
    d20_after = [d for d in my_health_at(now_dec22, 10)["days"] if d["day"] == "2026-12-20"][0]
    ok(d20_after["steps"] == 8100 and d20_after["exercises"] == [],
       "resending a day replaces previous totals and exercises cleanly")
    hd.delete_all(door=hd.DOOR)

# =========================================================================
print("5. Sleep past midnight, exact-midnight end (c), main sleep >=2h vs naps (b)")
# =========================================================================
with patch.object(toggles, "runs", side_effect=fake_runs):
    r_sl = hd.ingest_days([
        make_day(
            "2026-12-22",
            sleep_min=420,
            sleep_start="2026-12-21T23:15:00-05:00",
            sleep_end="2026-12-22T06:45:00-05:00",
            stages={"deep": 90, "light": 230, "rem": 100, "awake": 30},
        ),
        make_day(
            "2026-12-21",
            sleep_min=310,
            sleep_start="2026-12-21T01:20:00-05:00",
            sleep_end="2026-12-21T06:30:00-05:00",
        ),
        make_day(
            "2026-12-20",
            sleep_min=450,
            sleep_start="2026-12-20T04:15:00Z",
            sleep_end="2026-12-20T11:45:00Z",
        ),
    ], door=hd.DOOR, now=now_dec22)
    ok(r_sl["stored"] == 3, "sleep before midnight, after midnight, and UTC-Z crossing midnight accepted")
    mh_sl = {d["day"]: d for d in my_health_at(now_dec22, 5)["days"]}
    ok(mh_sl["2026-12-22"]["sleep"]["stages"] == {"awake": 30, "deep": 90, "light": 230, "rem": 100},
       "sleep stages preserved")
    ok(mh_sl["2026-12-20"]["sleep"]["start"] == "2026-12-19T23:15:00-05:00"
       and mh_sl["2026-12-20"]["sleep"]["end"] == "2026-12-20T06:45:00-05:00",
       "UTC sleep timestamps normalized to America/New_York")

    # (c) Sleep ending at exact midnight 00:00:00 belongs to the NEW day, refused on the old day
    dropped(hd.ingest_days, [make_day(
        "2026-12-21", sleep_min=240,
        sleep_start="2026-12-21T20:00:00-05:00", sleep_end="2026-12-22T00:00:00-05:00",
    )], door=hd.DOOR, now=now_dec22)
    r_mid_new = hd.ingest_days([make_day(
        "2026-12-22", sleep_min=240,
        sleep_start="2026-12-21T20:00:00-05:00", sleep_end="2026-12-22T00:00:00-05:00",
    )], door=hd.DOOR, now=now_dec22)
    ok(r_mid_new["stored"] == 1, "sleep ending at exact midnight belongs to the new day")

    # (b) Main sleep >= 2h vs naps
    hd.delete_all(door=hd.DOOR)
    seven_base = [make_day((date(2026, 12, 22) - timedelta(days=k)).isoformat(),
                           steps=8000, sleep_min=420) for k in range(1, 8)]
    # 1-hour afternoon nap only -> counts in day total, NEVER reported as last night's sleep!
    hd.ingest_days(seven_base + [make_day(
        "2026-12-22", steps=8000, sleep_min=60,
        sleep_start="2026-12-22T14:00:00-05:00", sleep_end="2026-12-22T15:00:00-05:00",
    )], door=hd.DOOR, now=ny(2026, 12, 22, 16, 0))
    ok(my_health_at(ny(2026, 12, 22, 16, 0), 1)["days"][0]["sleep"]["minutes"] == 60,
       "1h nap stored in day total")
    ok(hd.context_line(ny(2026, 12, 22, 16, 0), private=False, record=False) == "",
       "1h afternoon nap does not fire as last night's sleep")

    # 119 m (<2h) -> nap (no line); 120 m (exact 2h) -> main sleep (fires!)
    hd.ingest_days([make_day("2026-12-22", steps=8000, sleep_min=119)], door=hd.DOOR, now=ny(2026, 12, 22, 16, 0))
    ok(hd.context_line(ny(2026, 12, 22, 16, 0), private=False, record=False) == "", "119m sleep is under 2h -> no line")
    hd.ingest_days([make_day("2026-12-22", steps=8000, sleep_min=120)], door=hd.DOOR, now=ny(2026, 12, 22, 16, 0))
    ok(hd.context_line(ny(2026, 12, 22, 16, 0), private=False, record=False).startswith("Health: slept 2 h, usually 7 h."),
       "120m (exact 2h) qualifies as main sleep")

    # Multi-session sleep: 290m overnight + 60m nap -> day total 350m, line uses longest (290m)
    hd.ingest_days([make_day(
        "2026-12-22", steps=8000, sleep_min=350,
        sessions=[
            {"start": "2026-12-21T23:30:00-05:00", "end": "2026-12-22T04:20:00-05:00", "minutes": 290},
            {"start": "2026-12-22T14:00:00-05:00", "end": "2026-12-22T15:00:00-05:00", "minutes": 60},
        ],
    )], door=hd.DOOR, now=ny(2026, 12, 22, 16, 0))
    ok(my_health_at(ny(2026, 12, 22, 16, 0), 1)["days"][0]["sleep"]["minutes"] == 350,
       "multi-session day total includes nap (350m)")
    ok(hd.context_line(ny(2026, 12, 22, 16, 0), private=False, record=False).startswith("Health: slept 4 h 50 m, usually 7 h."),
       "multi-session line reports main sleep (290m = 4 h 50 m), not nap total")

    # Two short naps (90m + 100m = 190m total, neither >= 2h) -> no line
    hd.ingest_days([make_day(
        "2026-12-22", steps=8000, sleep_min=190,
        sessions=[
            {"start": "2026-12-22T02:00:00-05:00", "end": "2026-12-22T03:30:00-05:00", "minutes": 90},
            {"start": "2026-12-22T13:00:00-05:00", "end": "2026-12-22T14:40:00-05:00", "minutes": 100},
        ],
    )], door=hd.DOOR, now=ny(2026, 12, 22, 16, 0))
    ok(hd.context_line(ny(2026, 12, 22, 16, 0), private=False, record=False) == "",
       "two short naps (<2h each) never trigger main sleep line")
    hd.delete_all(door=hd.DOOR)

# =========================================================================
print("6. Fixed Health Connect exercise types & finished-only workouts (b)")
# =========================================================================
with patch.object(toggles, "runs", side_effect=fake_runs):
    # Unknown/arbitrary text ("abnormal glucose") is stored and shown as "workout"
    t_now = ny(2026, 12, 22, 11, 0)
    hd.ingest_days([make_day("2026-12-22", omit_sleep=True, steps=None, exercises=[
        {"type": "abnormal glucose", "start": "2026-12-22T09:30:00-05:00", "minutes": 30},
        {"type": "EXERCISE_TYPE_STRENGTH_TRAINING", "start": "2026-12-22T07:00:00-05:00", "minutes": 45},
    ])], door=hd.DOOR, now=t_now)
    exs = my_health_at(t_now, 1)["days"][0]["exercises"]
    ok([e["type"] for e in exs] == ["strength_training", "workout"],
       "fixed Health Connect list maps known enum and turns arbitrary text into 'workout': %r" % exs)
    ln_ex = hd.context_line(t_now, private=False, record=False)
    summary_ex = ln_ex.split(". Let ")[0]
    ok(summary_ex == "Health: 30 m workout 1 h ago"
       and "abnormal" not in summary_ex.lower() and "glucose" not in ln_ex.lower()
       and "workout workout" not in ln_ex,
       "unknown exercise shown cleanly as '30 m workout 1 h ago': %r" % summary_ex)

    # Unfinished workout (end_ts > now, including +60s clock slack) is NOT reported until finished
    hd.delete_all(door=hd.DOOR)
    hd.ingest_days([make_day("2026-12-22", omit_sleep=True, steps=None, exercises=[
        {"type": "running", "start": "2026-12-22T10:00:00-05:00", "minutes": 45}  # ends 10:45:00
    ])], door=hd.DOOR, now=ny(2026, 12, 22, 10, 44, 0))  # accepted within 2-min clock slack
    ok(hd.context_line(ny(2026, 12, 22, 10, 30, 0), private=False, record=False) == "",
       "ongoing workout (10:30, ends 10:45) does NOT fire")
    ok(hd.context_line(ny(2026, 12, 22, 10, 44, 59), private=False, record=False) == "",
       "workout 1s before finish does NOT fire")
    ok("45 m running workout just finished" in hd.context_line(ny(2026, 12, 22, 10, 45, 0), private=False, record=False),
       "workout fires at exact finish time (10:45:00)")
    ok("45 m running workout 3 h ago" in hd.context_line(ny(2026, 12, 22, 13, 45, 0), private=False, record=False),
       "finished workout at exact 3h boundary (13:45:00) fires")
    ok(hd.context_line(ny(2026, 12, 22, 13, 45, 1), private=False, record=False) == "",
       "finished workout at 3h 0m 1s (13:45:01) does not fire")
    hd.delete_all(door=hd.DOOR)

# =========================================================================
print("7. Medians with gaps & line rules at every edge")
# =========================================================================
with patch.object(toggles, "runs", side_effect=fake_runs):
    six_prior = [make_day((date(2026, 12, 22) - timedelta(days=k)).isoformat(), steps=8000, sleep_min=420)
                 for k in (1, 3, 5, 8, 11, 14)]
    older_outside = [make_day((date(2026, 12, 22) - timedelta(days=k)).isoformat(), steps=8000, sleep_min=420)
                     for k in (15, 16, 17)]
    today_bad = make_day("2026-12-22", steps=1000, sleep_min=240)
    hd.ingest_days(six_prior + older_outside + [today_bad], door=hd.DOOR, now=ny(2026, 12, 22, 19, 0))
    ok(hd.context_line(ny(2026, 12, 22, 19, 0), private=False) == "",
       "6 prior days in 14-day window (even with older days outside window) -> no usual, no line")
    mh6 = my_health_at(ny(2026, 12, 22, 19, 0), 7)
    ok(mh6["usual"]["sleep_minutes"] is None and mh6["usual"]["steps"] is None,
       "my_health usual is None with <7 days in 14-day window")

    hd.ingest_days([make_day((date(2026, 12, 22) - timedelta(days=2)).isoformat(), steps=8000, sleep_min=420)],
                   door=hd.DOOR, now=ny(2026, 12, 22, 19, 0))
    hd.ingest_days([make_day("2026-12-22", steps=8000, sleep_min=290)],
                   door=hd.DOOR, now=ny(2026, 12, 22, 10, 0))
    preview_line = hd.context_line(ny(2026, 12, 22, 10, 0), private=False, record=False)
    ok(preview_line.startswith("Health: slept 4 h 50 m, usually 7 h."),
       "exact contract example line: %r" % preview_line)
    ok("\n" not in preview_line, "context line is strictly one line")
    for phrase in ("quietly", "shorter, gentler, a lighter plan", "mention it only", "Never diagnose",
                   "never comment on weight", "never nag", "normal or abnormal", "his own usual", "doctor"):
        ok(phrase.lower() in preview_line.lower(), "line instructions cover %r" % phrase)
    ok(hd.screen(door=hd.DOOR, now=ny(2026, 12, 22, 10, 0))["told_today"] is None,
       "record=False (preview) does not write told_today")

    real_line = hd.context_line(ny(2026, 12, 22, 10, 5), private=False, record=True)
    ok(real_line == preview_line, "record=True returns same line")
    scr_told = hd.screen(door=hd.DOOR, now=ny(2026, 12, 22, 10, 6))
    ok(scr_told["told_today"] == "Health: slept 4 h 50 m, usually 7 h."
       and scr_told["told_today_line"] == real_line
       and scr_told["told_today_at"] == int(ny(2026, 12, 22, 10, 5).timestamp()),
       "screen reports what she was told today")

    for mins, expect in ((330, True), (331, False), (509, False), (510, True)):
        hd.ingest_days([make_day("2026-12-22", steps=8000, sleep_min=mins)],
                       door=hd.DOOR, now=ny(2026, 12, 22, 12, 0))
        ln = hd.context_line(ny(2026, 12, 22, 12, 0), private=False, record=False)
        ok(bool(ln) == expect, "sleep %dm vs 420m -> emit=%s" % (mins, expect))

    # Even-count median with gaps
    hd.delete_all(door=hd.DOOR)
    even_vals = [(1, 360), (2, 390), (4, 400), (6, 410), (7, 430), (9, 440), (12, 450), (14, 480)]
    hd.ingest_days([make_day((date(2026, 12, 22) - timedelta(days=k)).isoformat(),
                             steps=8000, sleep_min=v) for k, v in even_vals],
                   door=hd.DOOR, now=ny(2026, 12, 22, 12, 0))
    ok(my_health_at(ny(2026, 12, 22, 12, 0), 7)["usual"]["sleep_minutes"] == 420.0,
       "8-day median with gaps averages the two middle values (420.0)")

    # Independent per-metric gaps
    hd.delete_all(door=hd.DOOR)
    hd.ingest_days([make_day((date(2026, 12, 22) - timedelta(days=k)).isoformat(),
                             steps=8000, omit_sleep=(k > 5)) for k in range(1, 9)],
                   door=hd.DOOR, now=ny(2026, 12, 22, 19, 0))
    mh_split = my_health_at(ny(2026, 12, 22, 19, 0), 7)
    ok(mh_split["usual"]["steps"] == 8000 and mh_split["usual"]["sleep_minutes"] is None,
       "per-metric gap counts are independent (8 steps days vs 5 sleep days)")

    # Steps after 6 PM only + ratio & min-diff edges
    hd.ingest_days([make_day("2026-12-22", steps=2000, omit_sleep=True)],
                   door=hd.DOOR, now=ny(2026, 12, 22, 17, 59, 59))
    ok(hd.context_line(ny(2026, 12, 22, 17, 59, 59), private=False, record=False) == "",
       "steps never fire at 5:59:59 PM")
    ln_6pm = hd.context_line(ny(2026, 12, 22, 18, 0, 0), private=False, record=False)
    ok(ln_6pm.startswith("Health: 2,000 steps today, usually 8,000."),
       "steps fire at 6:00:00 PM: %r" % ln_6pm)
    for st_val, expect in ((4000, True), (4001, False), (11999, False), (12000, True)):
        hd.ingest_days([make_day("2026-12-22", steps=st_val, omit_sleep=True)],
                       door=hd.DOOR, now=ny(2026, 12, 22, 18, 30))
        ok(bool(hd.context_line(ny(2026, 12, 22, 18, 30), private=False, record=False)) == expect,
           "steps %d vs 8,000 at 6:30 PM -> emit=%s" % (st_val, expect))

    # Small median steps
    hd.delete_all(door=hd.DOOR)
    hd.ingest_days([make_day((date(2026, 12, 22) - timedelta(days=k)).isoformat(),
                             steps=1000, omit_sleep=True) for k in range(1, 8)],
                   door=hd.DOOR, now=ny(2026, 12, 22, 19, 0))
    hd.ingest_days([make_day("2026-12-22", steps=400, omit_sleep=True)], door=hd.DOOR, now=ny(2026, 12, 22, 19, 0))
    ok(hd.context_line(ny(2026, 12, 22, 19, 0), private=False, record=False) == "", "small-median diff <2000 stays quiet")
    hd.ingest_days([make_day("2026-12-22", steps=3000, omit_sleep=True)], door=hd.DOOR, now=ny(2026, 12, 22, 19, 0))
    ok("3,000 steps today, usually 1,000" in hd.context_line(ny(2026, 12, 22, 19, 0), private=False, record=False),
       "small-median diff >=2000 and >=150% fires")

    # Combined signals -> strictly ONE line
    hd.delete_all(door=hd.DOOR)
    hd.ingest_days([make_day((date(2026, 12, 22) - timedelta(days=k)).isoformat(),
                             steps=8000, sleep_min=420) for k in range(1, 8)] + [
        make_day("2026-12-22", steps=2000, sleep_min=290, exercises=[
            {"type": "running", "start": "2026-12-22T17:30:00-05:00", "minutes": 30}
        ])
    ], door=hd.DOOR, now=ny(2026, 12, 22, 19, 0))
    combo = hd.context_line(ny(2026, 12, 22, 19, 0), private=False, record=False)
    ok("\n" not in combo and "slept 4 h 50 m, usually 7 h" in combo
       and "2,000 steps today, usually 8,000" in combo and "30 m running workout 1 h ago" in combo,
       "multiple notable signals combine into one single plain line")

# =========================================================================
print("8. Day boundary (NY midnight), offset-required times, 2-min slack, DST (c)")
# =========================================================================
with patch.object(toggles, "runs", side_effect=fake_runs):
    hd.delete_all(door=hd.DOOR)
    # Day is never accepted before it begins in New York (even at 23:58:00 EST!)
    dropped(hd.ingest_days, [make_day("2026-12-23", steps=500)],
            door=hd.DOOR, now=ny(2026, 12, 22, 23, 58, 0))
    dropped(hd.ingest_days, [make_day("2026-12-23", steps=500)],
            door=hd.DOOR, now=ny(2026, 12, 22, 23, 59, 59))

    # Timestamps without offset or UTC are always refused
    for naive_ts in ("2026-12-22T07:00:00", "2026-11-01T01:30:00", "2026-03-08T02:30:00"):
        dropped(hd.ingest_days, [make_day(
            naive_ts[:10], omit_sleep=True, exercises=[{"type": "running", "start": naive_ts, "minutes": 20}]
        )], door=hd.DOOR, now=ny(2026, 12, 22, 12, 0))

    # 2-minute clock slack: +120s accepted, +121s refused
    base_t = ny(2026, 12, 22, 10, 0, 0)
    ok(hd.ingest_days([make_day("2026-12-22", sleep_min=420,
                                sleep_start="2026-12-22T03:02:00-05:00",
                                sleep_end="2026-12-22T10:02:00-05:00")],
                      door=hd.DOOR, now=base_t)["stored"] == 1,
       "timestamp at +120s (2-min slack) accepted")
    dropped(hd.ingest_days, [make_day("2026-12-22", sleep_min=420,
                                                  sleep_start="2026-12-22T03:02:01-05:00",
                                                  sleep_end="2026-12-22T10:02:01-05:00")],
            door=hd.DOOR, now=base_t)

    # NY midnight rollover + late-night workout crossing midnight
    hd.delete_all(door=hd.DOOR)
    hd.ingest_days([
        make_day("2026-12-21", steps=7000, omit_sleep=True, exercises=[
            {"type": "biking", "start": "2026-12-21T23:00:00-05:00", "minutes": 45}
        ]),
    ], door=hd.DOOR, now=ny(2026, 12, 21, 23, 59, 59))
    ln_21 = hd.context_line(ny(2026, 12, 21, 23, 59, 59), private=False, record=True)
    ok("45 m biking workout" in ln_21, "late-night workout fires at 23:59:59 EST")
    ok(hd.screen(door=hd.DOOR, now=ny(2026, 12, 21, 23, 59, 59))["told_today"] is not None,
       "told_today present at 23:59:59 EST (already next day in UTC)")
    ok(hd.screen(door=hd.DOOR, now=ny(2026, 12, 22, 0, 0, 0))["told_today"] is None,
       "told_today resets at 00:00:00 America/New_York")
    ln_after_mid = hd.context_line(ny(2026, 12, 22, 1, 30, 0), private=False, record=False)
    ok("45 m biking workout 1 h 45 m ago" in ln_after_mid,
       "yesterday's 23:00-23:45 workout still fires at 01:30 AM next day")

    # Spring forward: Sunday 2026-03-08 (23-hour day)
    hd.delete_all(door=hd.DOOR)
    spring_now = ny(2026, 3, 8, 12, 0)
    dropped(hd.ingest_days, [make_day(
        "2026-03-08", sleep_min=480,
        sleep_start="2026-03-07T23:00:00-05:00", sleep_end="2026-03-08T07:00:00-04:00",
    )], door=hd.DOOR, now=spring_now)
    r_sp = hd.ingest_days([
        make_day((date(2026, 3, 8) - timedelta(days=k)).isoformat(), steps=8000, sleep_min=420) for k in range(1, 8)
    ] + [
        make_day(
            "2026-03-08", steps=8000, sleep_min=420,
            sleep_start="2026-03-07T23:00:00-05:00", sleep_end="2026-03-08T07:00:00-04:00",
            exercises=[{"type": "running", "start": "2026-03-08T01:00:00-05:00", "minutes": 30}],
        ),
    ], door=hd.DOOR, now=spring_now)
    ok(r_sp["stored"] == 8, "spring-forward 420m real sleep (23:00 EST -> 07:00 EDT) accepted")
    ok("30 m running workout 3 h ago" in hd.context_line(ny(2026, 3, 8, 5, 30, 0), private=False, record=False),
       "spring-forward workout 3h real elapsed (01:30 EST -> 05:30 EDT) fires")
    ok(hd.context_line(ny(2026, 3, 8, 5, 30, 1), private=False, record=False) == "",
       "spring-forward workout 3h 0m 1s real elapsed does not fire")
    ok(my_health_at(ny(2026, 3, 9, 0, 30), 2)["days"][0]["day"] == "2026-03-08",
       "post-spring-forward midnight window keeps March 8")

    # Fall back: Sunday 2026-11-01 (25-hour day)
    hd.delete_all(door=hd.DOOR)
    fall_now = ny(2026, 11, 1, 19, 0)
    dropped(hd.ingest_days, [make_day(
        "2026-11-01", sleep_min=485,
        sleep_start="2026-10-31T23:00:00-04:00", sleep_end="2026-11-01T06:00:00-05:00",
    )], door=hd.DOOR, now=fall_now)
    r_fb = hd.ingest_days([
        make_day((date(2026, 11, 1) - timedelta(days=k)).isoformat(), steps=8000, sleep_min=420) for k in range(1, 8)
    ] + [
        make_day(
            "2026-11-01", steps=1000, sleep_min=480,
            sleep_start="2026-10-31T23:00:00-04:00", sleep_end="2026-11-01T06:00:00-05:00",
            exercises=[{"type": "walking", "start": "2026-11-01T01:00:00-04:00", "minutes": 30}],
        ),
    ], door=hd.DOOR, now=fall_now)
    ok(r_fb["stored"] == 8, "fall-back 480m real sleep (23:00 EDT -> 06:00 EST) accepted")
    ok("30 m walking workout 3 h ago" in hd.context_line(ny(2026, 11, 1, 3, 30, 0), private=False, record=False),
       "fall-back workout 3h real elapsed (01:30 EDT -> 03:30 EST) fires")
    ok(hd.context_line(ny(2026, 11, 1, 3, 30, 1), private=False, record=False) == "",
       "fall-back workout 3h 0m 1s real elapsed does not fire")
    ok(hd.context_line(ny(2026, 11, 1, 17, 59, 59), private=False, record=False) == "",
       "fall-back steps quiet at 17:59:59 EST")
    ok("1,000 steps today, usually 8,000" in hd.context_line(ny(2026, 11, 1, 18, 0, 0), private=False, record=False),
       "fall-back steps fire at 18:00:00 EST")

# =========================================================================
print("9. Private chat (mandatory arg, None fails closed, records nothing)")
# =========================================================================
with patch.object(toggles, "runs", side_effect=fake_runs):
    hd.delete_all(door=hd.DOOR)
    hd.ingest_days([make_day((date(2026, 12, 22) - timedelta(days=k)).isoformat(),
                             steps=8000, sleep_min=420) for k in range(1, 8)] + [
        make_day("2026-12-22", steps=1000, sleep_min=260)
    ], door=hd.DOOR, now=ny(2026, 12, 22, 19, 0))
    before_bytes = HEALTH_DB.read_bytes()
    rejects(TypeError, hd.context_line, ny(2026, 12, 22, 19, 0))
    for priv_val in (True, None, 1, "true", "false"):
        ok(hd.context_line(ny(2026, 12, 22, 19, 0), private=priv_val, record=True) == "",
           "private=%r emits nothing" % (priv_val,))
    ok(hd.screen(door=hd.DOOR, now=ny(2026, 12, 22, 19, 0))["told_today"] is None,
       "private chat records nothing in told_today")
    ok(HEALTH_DB.read_bytes() == before_bytes, "private chat never modifies health.db")

# =========================================================================
print("10. my_health(days up to 30): read-only, validation, guidance")
# =========================================================================
with patch.object(toggles, "runs", side_effect=fake_runs):
    for bad_days in (0, -1, 31, 90, True, False, "7", 3.5, None):
        r_bad = my_health_at(now_dec22, bad_days)
        ok(r_bad["ok"] is False and r_bad["code"] == "bad_request",
           "my_health refuses invalid days=%r" % (bad_days,))
    before_bytes = HEALTH_DB.read_bytes()
    mh7 = my_health_at(now_dec22, 7)
    mh30 = my_health_at(now_dec22, 30)
    ok(mh7["ok"] is True and len(mh7["days"]) == 7 and len(mh30["days"]) == 8,
       "my_health respects requested day window (7 vs 30)")
    ok(HEALTH_DB.read_bytes() == before_bytes, "my_health is strictly read-only")
    for phrase in ("quietly", "Never diagnose", "never comment on weight", "never nag",
                   "normal or abnormal", "his own usual", "doctor"):
        ok(phrase.lower() in hd.TOOL_DESCRIPTION.lower() and phrase.lower() in mh7["guidance"].lower(),
           "tool text & guidance cover %r" % phrase)

# =========================================================================
print("11. In-flight pause tests for switch-off and delete (a & g)")
# =========================================================================
with patch.object(toggles, "runs", side_effect=fake_runs):
    def _seed_pause_data():
        switch_state["on"] = True
        hd.delete_all(door=hd.DOOR)
        hd.ingest_days([make_day((date(2026, 12, 22) - timedelta(days=k)).isoformat(),
                                 steps=8000, sleep_min=420) for k in range(1, 8)] + [
            make_day("2026-12-22", steps=1000, sleep_min=260)
        ], door=hd.DOOR, now=ny(2026, 12, 22, 19, 0))

    def _run_paused(hook_attr, target_fn, mid_action):
        """Pause target_fn right after hook_attr runs, run mid_action on main thread, then resume."""
        orig = getattr(hd, hook_attr)
        entered = threading.Event()
        resume = threading.Event()
        box = {}

        def _wrapped(*args, **kwargs):
            res = orig(*args, **kwargs)
            entered.set()
            assert resume.wait(timeout=5), "timed out waiting to resume %s" % hook_attr
            return res

        def _worker():
            try:
                box["result"] = target_fn()
            except BaseException as exc:  # noqa: BLE001
                box["error"] = exc

        with patch.object(hd, hook_attr, side_effect=_wrapped):
            t = threading.Thread(target=_worker)
            t.start()
            assert entered.wait(timeout=5), "worker did not reach %s" % hook_attr
            mid_action()
            resume.set()
            t.join(timeout=5)
            assert not t.is_alive(), "worker hung on %s" % hook_attr
        if "error" in box:
            raise box["error"]
        return box["result"]

    # (a1) my_health paused after fetching rows -> switch off -> returns switched_off, no totals
    _seed_pause_data()
    r = _run_paused("_query_days", lambda: my_health_at(ny(2026, 12, 22, 19, 0), 7),
                    lambda: switch_state.__setitem__("on", False))
    ok(r["ok"] is False and r["code"] == "switched_off" and "days" not in r,
       "my_health paused after read returns switched_off when switch flips off")

    # (a2) my_health paused after fetching rows -> delete_all -> returns empty days
    _seed_pause_data()
    r = _run_paused("_query_days", lambda: my_health_at(ny(2026, 12, 22, 19, 0), 7),
                    lambda: hd.delete_all(door=hd.DOOR))
    ok(r["ok"] is True and r["days"] == [] and not HEALTH_DB.exists(),
       "my_health paused after read returns empty days after delete_all")

    # (a3) screen paused after fetching rows -> switch off -> returns empty off screen
    _seed_pause_data()
    r = _run_paused("_query_days", lambda: hd.screen(door=hd.DOOR, now=ny(2026, 12, 22, 19, 0)),
                    lambda: switch_state.__setitem__("on", False))
    ok(r["on"] is False and r["days"] == [] and r["last_day"] is None and r["told_today"] is None,
       "screen paused after read returns empty off screen when switch flips off")

    # (a4) screen paused after fetching rows -> delete_all -> returns empty screen, has_data False
    _seed_pause_data()
    r = _run_paused("_query_days", lambda: hd.screen(door=hd.DOOR, now=ny(2026, 12, 22, 19, 0)),
                    lambda: hd.delete_all(door=hd.DOOR))
    ok(r["has_data"] is False and r["days"] == [] and r["last_day"] is None and r["told_today"] is None,
       "screen paused after read returns empty screen after delete_all")

    # (a5) context_line paused after computing clauses -> switch off -> returns "" & does not write told_today
    _seed_pause_data()
    r = _run_paused("_workout_clause", lambda: hd.context_line(ny(2026, 12, 22, 19, 0), private=False, record=True),
                    lambda: switch_state.__setitem__("on", False))
    ok(r == "", "context_line paused after read returns '' when switch flips off")
    switch_state["on"] = True
    ok(hd.screen(door=hd.DOOR, now=ny(2026, 12, 22, 19, 0))["told_today"] is None,
       "paused context_line did not record told_today after switch-off")

    # (a6) context_line paused after computing clauses -> delete_all -> returns "" & does not recreate health.db
    _seed_pause_data()
    r = _run_paused("_workout_clause", lambda: hd.context_line(ny(2026, 12, 22, 19, 0), private=False, record=True),
                    lambda: hd.delete_all(door=hd.DOOR))
    ok(r == "" and not HEALTH_DB.exists(),
       "context_line paused after read returns '' and never recreates health.db after delete_all")

    # (a7) ingest_days paused during validation -> delete_all (switch stays ON!) -> drops batch & never recreates DB
    _seed_pause_data()
    r = _run_paused("_validate_days_batch",
                    lambda: hd.ingest_days([make_day("2026-12-22", steps=9999)], door=hd.DOOR, now=now_dec22),
                    lambda: hd.delete_all(door=hd.DOOR))
    ok(r["stored"] == 0 and not HEALTH_DB.exists(),
       "ingest_days paused during validation drops batch and never recreates health.db after delete_all")

    # (a8) ingest_days paused inside write transaction -> switch flips off -> rolls back, nothing stored or left on disk
    switch_state["on"] = True
    hd.delete_all(door=hd.DOOR)
    r = _run_paused("_prune_con",
                    lambda: hd.ingest_days([make_day("2026-12-22", steps=5555)], door=hd.DOOR, now=now_dec22),
                    lambda: switch_state.__setitem__("on", False))
    ok(r["stored"] == 0 and not HEALTH_DB.exists(),
       "ingest_days paused inside write transaction rolls back and leaves no health.db after switch-off")

    # (a9) ingest_days paused inside write transaction on existing DB -> switch flips off -> rolls back new row
    _seed_pause_data()
    r = _run_paused("_prune_con",
                    lambda: hd.ingest_days([make_day("2026-12-22", steps=4444)], door=hd.DOOR, now=now_dec22),
                    lambda: switch_state.__setitem__("on", False))
    ok(r["stored"] == 0, "ingest_days on existing DB rolls back when switch flips off mid-transaction")
    switch_state["on"] = True
    ok(my_health_at(ny(2026, 12, 22, 19, 0), 1)["days"][0]["steps"] == 1000,
       "rolled-back ingest left prior row unchanged (not 4444)")

# =========================================================================
print("12. 90-day retention, standalone prune(now) (e), and Delete health data")
# =========================================================================
with patch.object(toggles, "runs", side_effect=fake_runs):
    hd.delete_all(door=hd.DOOR)
    ok(hd.prune(now_dec22) == 0 and not HEALTH_DB.exists(),
       "prune() on missing health.db returns 0 and never creates health.db")

    day0 = date(2026, 9, 24)
    hd.ingest_days([make_day(day0.isoformat(), steps=7000, sleep_min=420, exercises=[
        {"type": "walking", "start": "2026-09-24T09:00:00-04:00", "minutes": 30}
    ])], door=hd.DOOR, now=ny(2026, 9, 24, 10, 0))
    hd.context_line(ny(2026, 9, 24, 10, 0), private=False, record=True)

    # At age 89 days (2026-12-22): kept
    day89 = day0 + timedelta(days=89)
    ok(hd.prune(ny(day89.year, day89.month, day89.day, 12, 0)) == 0, "prune at age 89 keeps day0")

    # (e) Standalone prune(now) at age 90 days WITHOUT any phone sync deletes all tables (even with switch OFF!)
    day90 = day0 + timedelta(days=90)
    switch_state["on"] = False
    removed_n = hd.prune(ny(day90.year, day90.month, day90.day, 12, 0))
    ok(removed_n == 1, "standalone prune(now) removes expired day at age 90 without any sync (even when switch off)")
    with closing(sqlite3.connect(HEALTH_DB)) as db:
        ok(db.execute("select count(*) from daily_health where day = ?", (day0.isoformat(),)).fetchone()[0] == 0
           and db.execute("select count(*) from exercise_sessions where day = ?", (day0.isoformat(),)).fetchone()[0] == 0
           and db.execute("select count(*) from health_told where day = ?", (day0.isoformat(),)).fetchone()[0] == 0,
           "standalone prune(now) cleared daily_health, exercise_sessions and health_told")
    switch_state["on"] = True

    # Sending an already-expired day (>90d old) is not retained
    old_day = (day90 - timedelta(days=95)).isoformat()
    r_old = hd.ingest_days([make_day(old_day, steps=6000)], door=hd.DOOR,
                           now=ny(day90.year, day90.month, day90.day, 12, 0))
    ok(r_old["stored"] == 0 and r_old["dropped"] == 1, "expired day in batch is not retained")

    # Turning switch OFF while data exists stops everything
    hd.ingest_days([make_day(day90.isoformat(), steps=7200)], door=hd.DOOR,
                   now=ny(day90.year, day90.month, day90.day, 12, 0))
    switch_state["on"] = False
    ok(hd.context_line(ny(day90.year, day90.month, day90.day, 12, 0), private=False) == "",
       "switch off stops context_line")
    ok(my_health_at(ny(day90.year, day90.month, day90.day, 12, 0), 7)["code"] == "switched_off",
       "switch off stops my_health")
    scr_paused = hd.screen(door=hd.DOOR, now=ny(day90.year, day90.month, day90.day, 12, 0))
    ok(scr_paused["on"] is False and scr_paused["has_data"] is True and scr_paused["days"] == []
       and scr_paused["last_day"] is None and scr_paused["told_today"] is None,
       "switch off stops screen from reading data while still reporting has_data")

    # Delete health data removes file + sidecars while leaving sibling context.db untouched
    sibling_ctx = DATA / "context" / "context.db"
    sibling_ctx.write_bytes(b"sibling-context-placeholder")
    for sfx in ("-wal", "-shm", "-journal"):
        (DATA / "context" / ("health.db" + sfx)).write_bytes(b"sidecar-" + sfx.encode())

    st_del, res_del = hd_app.handle_post({"action": "delete"}, door=hd.DOOR,
                                         now=ny(day90.year, day90.month, day90.day, 12, 0))
    ok(st_del == 200 and res_del["ok"] is True and res_del["deleted"] is True and res_del["has_data"] is False,
       "Delete health data removes file even when switch is off")
    ok(not HEALTH_DB.exists()
       and all(not (DATA / "context" / ("health.db" + sfx)).exists() for sfx in ("-wal", "-shm", "-journal")),
       "health.db and -wal/-shm/-journal sidecars removed")
    ok(sibling_ctx.exists(), "Delete health data leaves sibling context.db untouched")
    st_del2, res_del2 = hd_app.handle_post({"action": "delete"}, door=hd.DOOR)
    ok(st_del2 == 200 and res_del2["deleted"] is False, "Delete health data is idempotent")
    sibling_ctx.unlink()
    switch_state["on"] = True

# =========================================================================
print("13. Backup & Installer skip health.db + -wal/-shm/-journal + compressed tar.gz inspection (g)")
# =========================================================================
with patch.object(toggles, "runs", side_effect=fake_runs):
    hd.ingest_days([make_day("2026-12-22", steps=9876, sleep_min=415)], door=hd.DOOR, now=now_dec22)
    sidecar_secrets = {
        "health.db.bak-test": b"HEALTH_BAK_SECRET_7740",
        "health.db-wal": b"HEALTH_WAL_SECRET_7741",
        "health.db-shm": b"HEALTH_SHM_SECRET_7742",
        "health.db-journal": b"HEALTH_JOURNAL_SECRET_7743",
    }
    for fname, payload in sidecar_secrets.items():
        (DATA / "context" / fname).write_bytes(payload)
    # Seed a normal DB + code/logs files so compressed archives are genuinely populated and inspected
    tools.open_db().close()
    (HOME / "code").mkdir(exist_ok=True)
    (HOME / "code" / "rivia_server.py").write_text("# test\n", encoding="utf-8")
    (DATA / "logs").mkdir(exist_ok=True)
    (DATA / "logs" / "server.log").write_text("INFO started\n", encoding="utf-8")

    ok("context" in gcal.PRIVATE_DIRS, "rivia_gcal.PRIVATE_DIRS includes 'context'")
    ok(not any("health" in n for n in gcal._backup_names()), "health.db excluded from gcal._backup_names()")
    ok(not any("health" in b[0] or "health" in b[1] or "health" in b[2] for b in gcal.bak_items()),
       "health.db and sidecars/.bak excluded from gcal.bak_items()")
    for kind in gcal.ARCHIVES:
        ok(not any("health" in arc for arc, _ in gcal.archive_entries(kind)),
           "health.db excluded from %s archive" % kind)
    ok("health.db" not in gcal.restore_text(), "health.db never listed in RESTORE.md")

    _fake_uploads = []
    _fake_files = {}
    _next_id = {"n": 0}

    def _extract_multipart_media(body_bytes: bytes) -> bytes:
        # Multipart upload has boundary, JSON part, then binary part after second CRLFCRLF
        parts = body_bytes.split(b"\r\n\r\n")
        if len(parts) < 3:
            return body_bytes
        media = b"\r\n\r\n".join(parts[2:])
        # Strip trailing boundary line (\r\n--<boundary>--)
        idx = media.rfind(b"\r\n--")
        return media[:idx] if idx != -1 else media

    def _fake_http(method, url, headers=None, data=None, timeout=None):
        if method == "POST" and "upload/drive/v3/files" in url:
            body_bytes = data or b""
            _next_id["n"] += 1
            fid = "f-%d" % _next_id["n"]
            meta_m = re.search(rb'"name"\s*:\s*"([^"]+)"', body_bytes)
            fname = meta_m.group(1).decode("utf-8", "replace") if meta_m else "unknown"
            _fake_uploads.append((fname, _extract_multipart_media(body_bytes)))
            _fake_files[fid] = {"id": fid, "name": fname, "modifiedTime": "2026-12-22T10:00:00Z"}
            return 200, {}, json.dumps(_fake_files[fid]).encode()
        if method == "POST" and "/drive/v3/files" in url:
            obj = json.loads((data or b"{}").decode())
            _next_id["n"] += 1
            fid = "dir-%d" % _next_id["n"]
            _fake_files[fid] = {"id": fid, "name": obj.get("name", ""), "mimeType": obj.get("mimeType", "")}
            return 200, {}, json.dumps(_fake_files[fid]).encode()
        if method == "GET" and "/drive/v3/files/" in url:
            fid = url.split("/drive/v3/files/", 1)[1].split("?", 1)[0]
            return 200, {}, json.dumps(_fake_files.get(fid, {"id": fid, "trashed": False})).encode()
        return 200, {}, b'{"id":"ok","modifiedTime":"2026-12-22T10:00:00Z"}'

    with patch.object(gcal, "http_request", side_effect=_fake_http), \
         patch.object(gcal, "load_tokens", return_value={"scope": gcal.SCOPE_DRIVE_FILE}), \
         patch.object(gcal, "access_token", return_value=("fake-token", {})):
        bk = gcal.run_drive_backup()

    ok(bk.get("ok") is True and len(_fake_uploads) > 0, "end-to-end fake Drive backup ran and uploaded normal files")
    ok(any("core.db" in name for name, _ in _fake_uploads), "fake Drive backup uploaded core.db")
    ok(not any("health" in name.lower() for name, _ in _fake_uploads),
       "fake Drive backup uploaded zero health files (%s)" % [n for n, _ in _fake_uploads])

    # Inspect BOTH raw payloads AND decompressed contents of every .tar.gz upload!
    forbidden_bytes = (
        b"daily_health", b"9876",
        b"HEALTH_BAK_SECRET_7740", b"HEALTH_WAL_SECRET_7741",
        b"HEALTH_SHM_SECRET_7742", b"HEALTH_JOURNAL_SECRET_7743",
    )
    inspected_tars = 0
    for up_name, media in _fake_uploads:
        for fb in forbidden_bytes:
            ok(fb not in media, "raw upload %s contains no %r" % (up_name, fb))
        if up_name.endswith(".tar.gz"):
            inspected_tars += 1
            with tarfile.open(fileobj=io.BytesIO(media), mode="r:gz") as tf:
                for member in tf.getmembers():
                    ok("health" not in member.name.lower(),
                       "compressed archive %s has no health member (%s)" % (up_name, member.name))
                    if member.isfile():
                        content = tf.extractfile(member).read()
                        for fb in forbidden_bytes:
                            ok(fb not in content,
                               "decompressed %s:%s contains no %r" % (up_name, member.name, fb))
    ok(inspected_tars >= 2, "inspected decompressed contents of %d .tar.gz archives" % inspected_tars)

    # Installer (rivia-install.sh) skips health.db and -wal/-shm/-journal while copying core.db
    install_candidates = [
        Path(_REAL_HOME) / "claude-work" / "coord" / "ops" / "rivia-install.sh",
        Path(_paths.CODE).parent.parent / "claude-work" / "coord" / "ops" / "rivia-install.sh",
    ]
    installer_path = next((p for p in install_candidates if p.is_file()), None)
    ok(installer_path is not None, "located rivia-install.sh to verify installer exclusion")
    installer_text = installer_path.read_text(encoding="utf-8")
    m = re.search(r"python3 - \"\$B\" \"\$R\" <<'EOF'\n(.*?)\nEOF", installer_text, re.S)
    ok(m is not None and '"context"' in m.group(1), "rivia-install.sh safety-copy snippet explicitly skips context")
    safety_dest = HOME / "pre-install-test"
    safety_dest.mkdir()
    r_inst = subprocess.run(
        [sys.executable, "-c", m.group(1), str(safety_dest), str(DATA)],
        capture_output=True, text=True, timeout=30,
    )
    ok(r_inst.returncode == 0, "rivia-install.sh safety-copy snippet ran cleanly (%s)" % r_inst.stderr)
    ok((safety_dest / "core.db").is_file(), "installer safety copy DID copy normal core.db")
    ok(not (safety_dest / "context").exists()
       and not any("health" in p.name.lower() for p in safety_dest.rglob("*")),
       "installer safety copy SKIPPED ~/rivia/context/health.db and all -wal/-shm/-journal/.bak files")
    for fname in sidecar_secrets:
        (DATA / "context" / fname).unlink()

# =========================================================================
print("14. Isolation: emotion state, body signals, mood & talk queue identical with and without health data")
# =========================================================================
def _imports_of(path):
    tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    mods = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            mods.add(node.module.split(".")[0])
    return mods


forbidden_imports = {
    "rivia_emotion", "rivia_inject", "rivia_appraisal", "rivia_stress", "rivia_confidence",
    "rivia_caution", "rivia_body_signals", "rivia_body_collect", "rivia_body_shadow",
    "rivia_body_cap", "rivia_normal", "rivia_live", "rivia_health", "rivia_reading",
    "rivia_style", "rivia_speak", "rivia_triggers", "rivia_memory", "rivia_gcal",
    "rivia_google", "rivia_tools", "rivia_registry", "fastmcp", "mcp",
}
for mod_file in (_paths.src("rivia_health_data.py"), _paths.src("rivia_health_data_app.py")):
    found_bad = _imports_of(mod_file) & forbidden_imports
    ok(not found_bad, "%s imports no forbidden modules (%s)" % (os.path.basename(mod_file), sorted(found_bad)))
for code_file in _paths.code_files():
    base = os.path.basename(code_file)
    if base in ("rivia_health_data.py", "rivia_health_data_app.py"):
        continue
    if base in ("rivia_memory_app.py", "rivia_registry.py", "rivia_dream.py"):
        continue   # wave 2 wiring: the reply's health line, the my_health tool, the nightly prune (never mood, body or talk)
    ok("rivia_health_data" not in _imports_of(code_file),
       "%s does not feed off rivia_health_data" % base)

_frozen = int(ny(2026, 12, 22, 19, 0).timestamp())
_orig_now_s = rtime.now_s
rtime.now_s = lambda: _frozen
try:
    hd.delete_all(door=hd.DOOR)
    emo.write(0.15, -0.05, 0.10, cause="health isolation baseline", door="code")
    fake_body_read = lambda cursor=None, window_s=900: (
        {"temperature_c": 31.0, "memory_used_pct": 42.0, "storage_free_pct": 65.0,
         "battery_pct": 85.0, "response_ms": 120.0, "error_rate": 0.0},
        {},
        {"at": _frozen},
    )

    def _capture_system_state(tick_ts):
        tick = body_collect.collect_once(now=tick_ts, read=fake_body_read)
        st = emo.read_all()
        hist = emo.history(50)
        line = inject.build_line(st["emotion"]["v"], st["emotion"]["a"], st["emotion"]["d"])
        talk = speak.context(preview=True)
        return {
            "emotion": {k: (v["v"], v["a"], v["d"], v["updated"]) for k, v in st.items()},
            "history": hist,
            "mood_line": line,
            "talk": talk,
            "body_signals": tick["signals"],
            "body_shadow": tick.get("shadow"),
        }

    state_without = _capture_system_state(_frozen)

    with patch.object(toggles, "runs", side_effect=fake_runs):
        hd.ingest_days([make_day((date(2026, 12, 22) - timedelta(days=k)).isoformat(),
                                 steps=10000, sleep_min=480, resting_hr=58, avg_hr=72) for k in range(1, 8)] + [
            make_day("2026-12-22", steps=50, sleep_min=120, resting_hr=110, avg_hr=155, exercises=[
                {"type": "hiit", "start": "2026-12-22T18:00:00-05:00", "minutes": 45}
            ])
        ], door=hd.DOOR, now=_frozen)
        extreme_line = hd.context_line(_frozen, private=False, record=True)
        ok(bool(extreme_line), "extreme health data triggers context line")
        ok(my_health_at(_frozen, 14)["ok"] is True, "my_health succeeds on extreme data")
        ok(hd.screen(door=hd.DOOR, now=_frozen)["ok"] is True, "screen succeeds on extreme data")

    state_with = _capture_system_state(_frozen)
    ok(state_with["emotion"] == state_without["emotion"], "emotion state is identical with and without health data")
    ok(state_with["history"] == state_without["history"], "emotion change_log is identical with and without health data")
    ok(state_with["mood_line"] == state_without["mood_line"], "mood injection line is identical with and without health data")
    ok(state_with["body_signals"] == state_without["body_signals"], "body signals identical with and without health data")
    ok(state_with["body_shadow"] == state_without["body_shadow"], "body shadow dials identical with and without health data")
    ok(state_with["talk"] == state_without["talk"] and state_with["talk"]["waiting"] == 0,
       "no talk items created from health data")
finally:
    rtime.now_s = _orig_now_s

# =========================================================================
print("15. No health numbers in any log, stdout, stderr, error text, or calls table")
# =========================================================================
sentinels = ("14327", "1293", "63.4", "87.6", "1389", "987654", "317", "2491", "rowing")
log_buf = io.StringIO()
mem_handler = logging.StreamHandler(log_buf)
root_logger = logging.getLogger()
root_logger.addHandler(mem_handler)
out_buf, err_buf = io.StringIO(), io.StringIO()

try:
    late_dec22 = ny(2026, 12, 22, 23, 55)
    with patch.object(toggles, "runs", side_effect=fake_runs), at_time(late_dec22):
        hd.delete_all(door=hd.DOOR)
        logged_routes = [server._logged_route(r, "app_health_data", "route.health") for r in hd_app.routes()]
        app_tok = {"Authorization": "Bearer " + auth.mint_door_token("app", 1)["token"]}
        with redirect_stdout(out_buf), redirect_stderr(err_buf):
            with TestClient(auth.build_app(extra_routes=logged_routes)) as client:
                r_ok = client.post(hd_app.SETTINGS_PATH, headers=app_tok, json={"days": [
                    make_day("2026-12-22", steps=14327, sleep_min=1293, resting_hr=63.4, avg_hr=87.6, exercises=[
                        {"type": "rowing", "start": "2026-12-22T00:05:00-05:00", "minutes": 1389}
                    ])
                ]})
                r_bad1 = client.post(hd_app.SETTINGS_PATH, headers=app_tok,
                                     json={"days": [{"day": "2026-12-22", "steps": 987654}]})
                r_bad2 = client.post(hd_app.SETTINGS_PATH, headers=app_tok,
                                     json={"days": [{"day": "2026-12-22", "resting_hr": 317}]})
                r_bad3 = client.post(hd_app.SETTINGS_PATH, headers=app_tok,
                                     json={"days": [{"day": "2026-12-22", "sleep": {"minutes": 2491}}]})
                r_scr = client.get(hd_app.SCREEN_PATH, headers=app_tok)
                hd.context_line(late_dec22, private=False, record=True)
                hd.my_health(7)
                r_del = client.post(hd_app.SETTINGS_PATH, headers=app_tok, json={"action": "delete"})
finally:
    root_logger.removeHandler(mem_handler)

ok(r_ok.status_code == 200 and r_scr.status_code == 200 and r_del.status_code == 200,
   "logged HTTP round-trips succeeded")
ok(all(r.status_code == 400 or (r.status_code == 200 and r.json().get("dropped", 0) >= 1) for r in (r_bad1, r_bad2, r_bad3)),
   "invalid sentinel requests returned 400, or were dropped and counted")

error_texts = r_bad1.text + "\n" + r_bad2.text + "\n" + r_bad3.text
for s in ("987654", "317", "2491"):
    ok(s not in error_texts, "HTTP 400 error text does not echo health number %s" % s)

combined_streams = out_buf.getvalue() + "\n" + err_buf.getvalue() + "\n" + log_buf.getvalue()
for s in sentinels:
    ok(s not in combined_streams, "stdout/stderr/logging contain no health number %s" % s)

if (DATA / "core.db").exists():
    with closing(sqlite3.connect(DATA / "core.db")) as cdb:
        calls_dump = "\n".join(cdb.iterdump())
    for s in sentinels:
        ok(s not in calls_dump, "core.db calls table contains no health number %s" % s)

for root, _dirs, files in os.walk(DATA):
    for fn in files:
        fpath = Path(root) / fn
        raw_text = fpath.read_bytes().decode("latin-1")
        for s in sentinels:
            ok(s not in raw_text, "file %s contains no health number %s" % (fpath.relative_to(DATA), s))

# =========================================================================
print("16. T215: odd days and trackers that overlap never fail the whole sync")
# =========================================================================
later = ny(2026, 12, 23, 12, 0)


def _stored(day):
    with closing(sqlite3.connect(str(HEALTH_DB))) as c:
        sl = c.execute("select sleep_minutes, main_sleep_minutes, sleep_start from daily_health where day=?", (day,)).fetchone()
        ex = c.execute("select kind, start, minutes from exercise_sessions where day=? order by start_ts", (day,)).fetchall()
    return sl, ex


with patch.object(toggles, "runs", side_effect=fake_runs):
    hd.delete_all(door=hd.DOOR)
    # one odd day among good ones: the good ones are stored, the odd one counted
    r = hd.ingest_days([make_day("2026-12-20", steps=100), {"day": "2026-12-21", "steps": -5}, make_day("2026-12-22", steps=300)],
                       door=hd.DOOR, now=later)
    ok(r["stored"] == 2 and r["dropped"] == 1, "one odd day: the rest stored, the odd one counted in dropped (%s)" % (r,))

    # 1. main sleep + an evening nap: first start and last end are 24 h 30 m apart
    hd.delete_all(door=hd.DOOR)
    r = hd.ingest_days([{"day": "2026-12-22", "sleep": {
        "minutes": 480 + 60, "start": "2026-12-21T22:00:00-05:00", "end": "2026-12-22T22:30:00-05:00",
        "sessions": [{"start": "2026-12-21T22:00:00-05:00", "end": "2026-12-22T06:00:00-05:00", "minutes": 480},
                     {"start": "2026-12-22T21:30:00-05:00", "end": "2026-12-22T22:30:00-05:00", "minutes": 60}]}}],
                       door=hd.DOOR, now=later)
    sl, _ex = _stored("2026-12-22")
    ok(r["stored"] == 1 and sl[0] == 540 and sl[1] == 480 and "2026-12-21T22:00" in sl[2],
       "a day over 24 hours apart is judged by its sessions (%s %s)" % (r, sl))

    # 2. a watch and a phone record the same night
    hd.delete_all(door=hd.DOOR)
    r = hd.ingest_days([{"day": "2026-12-22", "sleep": {
        "minutes": 840, "start": "2026-12-21T23:00:00-05:00", "end": "2026-12-22T06:05:00-05:00",
        "stages": {"light": 600, "deep": 240},
        "sessions": [{"start": "2026-12-21T23:00:00-05:00", "end": "2026-12-22T06:00:00-05:00", "minutes": 420},
                     {"start": "2026-12-21T23:05:00-05:00", "end": "2026-12-22T06:05:00-05:00", "minutes": 420}]}}],
                       door=hd.DOOR, now=later)
    sl, _ex = _stored("2026-12-22")
    ok(r["stored"] == 1 and 420 <= sl[0] <= 425 and sl[1] == sl[0], "overlapping sleep is counted once (%s %s)" % (r, sl))

    # 3. overlapping exercise counted once; the day's total capped at the day
    hd.delete_all(door=hd.DOOR)
    r = hd.ingest_days([{"day": "2026-12-22", "exercises": [
        {"type": "running", "start": "2026-12-22T07:00:00-05:00", "minutes": 30},
        {"type": "running", "start": "2026-12-22T07:10:00-05:00", "minutes": 30}]}], door=hd.DOOR, now=later)
    _sl, ex = _stored("2026-12-22")
    ok(r["stored"] == 1 and len(ex) == 1 and ex[0][2] == 40, "overlapping exercise is merged, time counted once (%s)" % (ex,))
    hd.delete_all(door=hd.DOOR)
    r = hd.ingest_days([{"day": "2026-12-22", "exercises": [
        {"type": "walking", "start": "2026-12-22T00:05:00-05:00", "minutes": 800},
        {"type": "cycling", "start": "2026-12-22T14:00:00-05:00", "minutes": 700}]}], door=hd.DOOR, now=later)
    _sl, ex = _stored("2026-12-22")
    ok(r["stored"] == 1 and sum(e[2] for e in ex) == 1440, "exercise totals are capped at the day (%s)" % (ex,))

    # 4. an exercise rounded down across midnight belongs to the day it was sent for
    hd.delete_all(door=hd.DOOR)
    r = hd.ingest_days([{"day": "2026-12-22", "exercises": [
        {"type": "running", "start": "2026-12-21T23:29:40-05:00", "minutes": 30}]}], door=hd.DOOR, now=later)
    _sl, ex = _stored("2026-12-22")
    ok(r["stored"] == 1 and r["dropped"] == 0 and len(ex) == 1, "a midnight-crossing exercise rounded down is kept (%s %s)" % (r, ex))
    hd.delete_all(door=hd.DOOR)

print("PASS test_health_data (%d checks)" % COUNT["n"])
