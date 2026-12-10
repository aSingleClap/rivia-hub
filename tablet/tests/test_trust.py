"""Emotion spec Step 6.8: the off switch, the hard limits and the action log. Throwaway RIVIA_DIR.
  1. the old 6.6 trust number and 6.7 unlock ladder are retired (Dec 7, refactor piece 3b); trust_unlocks.json stays
  2. hard limits stay listed, each with its reason
  3. the off switch: app button or tablet terminal only; a broken file reads as ON
  4. every kill is in the action log with its reason; no tool module imports Step 6
  5. no fear words; refuses emotion.db
    python test_trust.py
"""
import glob, json, os, sqlite3, sys, tempfile

import _paths  # tests/_paths.py: the one place tests learn where the code is
_paths.add_code_to_path()
TMP = tempfile.mkdtemp()
os.environ.update(HOME=TMP, RIVIA_DIR=os.path.join(TMP, "rivia"))
os.environ.pop("RIVIA_TRUST_KILL", None)
import rivia_trust as tr  # noqa: E402

COUNT = {"n": 0}
DAY = 86400
NOW = 1_800_000_000


def ok(cond, label):
    assert cond, label
    COUNT["n"] += 1
    print("  ok ·", label)


def raises(fn, code):
    try:
        fn()
    except tr.TrustError as e:
        return e.code == code
    return False


print("1. the old trust number and unlocks are retired (Dec 7, refactor piece 3b)")
for gone in ("trust", "ladder", "UNLOCKS", "KIND_WEIGHTS", "MISS_WEIGHTS", "set_unlock", "switched_on",
             "bring_up_words", "last_brought_up", "SUGGEST_EVERY_DAYS", "TUNE", "UNLOCK_FILE"):
    ok(not hasattr(tr, gone), "rivia_trust.%s is gone" % gone)
unl = os.path.join(TMP, "rivia", "trust_unlocks.json")
os.makedirs(os.path.dirname(unl), exist_ok=True)
with open(unl, "w") as f:
    f.write('{"version": 1, "on": {"speak_up": {"at": 1}}}')
con = sqlite3.connect(":memory:", isolation_level=None)

print("2. hard limits stay")
ok({"spend_money", "send_as_jordan", "delete_data", "edit_self", "root", "kill_switch"} <= set(tr.HARD_LIMITS),
   "the hard limits are all still listed")
ok(json.dumps(tr.HARD_LIMITS) and all(isinstance(w, str) and w for w in tr.HARD_LIMITS.values()),
   "each with its plain reason")

print("3. the off switch")
ok(tr.kill_state()["killed"] is False, "off by default")
ok(raises(lambda: tr.set_kill(True, door="gemini"), "not_allowed"), "she can't reach the off switch")
k = tr.set_kill(True, door="termux", now=NOW, con=con)
ok(k["killed"] and k["since"] == NOW, "`rivia trust kill` on the tablet works and counting starts over from now")
k = tr.set_kill(False, door="app_button", now=NOW + 60, con=con)
ok(not k["killed"] and k["since"] == NOW, "clearing it keeps the fresh start")
os.environ["RIVIA_TRUST_KILL"] = "1"
ok(tr.kill_state()["killed"], "RIVIA_TRUST_KILL=1 also works")
os.environ.pop("RIVIA_TRUST_KILL")
with open(os.path.join(TMP, "rivia", tr.KILL_FILE), "w") as f:
    f.write("not json")
ok(tr.kill_state()["killed"], "a broken off-switch file reads as ON: when in doubt, everything asks first")

print("4. the log, and who imports this")
acts = tr.actions(con, 50)
kinds = [a["kind"] for a in acts]
ok({"killed", "unkilled"} <= set(kinds), "every switch is logged: %r" % kinds)
ok(all(a["reason"] and a["who"].startswith("jordan") for a in acts), "each with a reason and who did it")
tr.set_kill(False, door="app_button", note="try it", now=NOW + 90, con=con)
ok(tr.actions(con, 1)[0]["reason"] == "try it", "your note is the reason")
ok(open(unl).read() == '{"version": 1, "on": {"speak_up": {"at": 1}}}', "trust_unlocks.json is left on disk untouched")
step6 = ("rivia_trust", "rivia_predict", "rivia_satisfaction", "rivia_area_confidence", "rivia_trust_shadow",
         "rivia_trust_settings", "rivia_trust_app")
for p in ("rivia_tools.py", "rivia_registry.py"):
    path = _paths.src(p)
    if os.path.exists(path):
        src = open(path).read()
        ok(not any("import %s" % m in src for m in step6), "%s (her tools) imports no Step 6 code" % p)

print("5. guards")
d = tempfile.mkdtemp()
try:
    tr.log_action(sqlite3.connect(os.path.join(d, "emotion.db")), "x", "y", "z", "code", NOW)
    ok(False, "emotion.db refused")
except ValueError:
    ok(True, "emotion.db is refused")
trust_files = [f for f in _paths.code_files() if os.path.basename(f).startswith("rivia_trust")]  # code_files() raises under 50
ok(len(trust_files) >= 4, "the no-fear-words check found the trust files (%d, expected >= 4)" % len(trust_files))
for f in trust_files:   # rivia_predict.py went with scheduling (Dec 6)
    s = open(f).read().lower()
    ok(not any(w in s for w in ("scared", "afraid", "fearful")), "%s: no fear words" % os.path.basename(f))

print("\n%d checks passed" % COUNT["n"])
