"""Emotion spec Step 6.9: Step 6's adjustable values, one small card per piece. Throwaway RIVIA_DIR.
  1. the code is the source of truth: no file means the code's values; every value has words, a range and a piece
  2. only your app's button saves; every change is checked first and a bad one saves nothing
  3. safety limits are locked and refused by name
  4. values that wouldn't fit together are refused (flag clears higher than it starts, floor under the flag...)
  5. reset one setting, one piece, or all; every save and reset is logged with old and new
  6. a broken file falls back to the code's values with a plain note; Step 6 reads the values through one place
  7. the old trust tune and unlock lines are retired (Dec 7, piece 3b): a saved edit to one is skipped, the rest apply
    python test_trust_settings.py
"""
import json, os, sys, tempfile

import _paths  # tests/_paths.py: the one place tests learn where the code is
_paths.add_code_to_path()
TMP = tempfile.mkdtemp()
os.environ.update(HOME=TMP, RIVIA_DIR=os.path.join(TMP, "rivia"))
import rivia_trust_settings as ts  # noqa: E402
import rivia_trust as tr  # noqa: E402

COUNT = {"n": 0}


def ok(cond, label):
    assert cond, label
    COUNT["n"] += 1
    print("  ok ·", label)


def raises(fn, code):
    try:
        fn()
    except ts.SettingsError as e:
        return e.code == code
    return False


print("1. the code is the source of truth")
eff = ts.effective()
ok(not eff["changed"] and eff["values"] == ts.defaults(), "no file: the code's values")
ok("sat.quiet_weight" not in eff["values"] and "sat.quiet_weight" not in ts.SETTINGS,
   "no quiet-day weight any more (Dec 7, D1: there are no quiet good days)")
ok("quiet_weight" not in ts.sat_tune() and set(ts.sat_tune()) == {"half_life_days"},
   "Step 6 reads only the fade (the words weight went with the satisfaction number)")
ok(not any(p.startswith(("trust.", "unlock.")) for p in ts.SETTINGS), "no trust tune or unlock lines any more")
ok(list(ts.PIECES) == ["6.3", "6.4", "6.5"], "pieces 6.3 to 6.5 only (6.6 trust and 6.7 unlocks retired)")
ok(all(s["piece"] in ts.PIECES and s["words"] and s["lo"] < s["hi"] for s in ts.SETTINGS.values()),
   "every value has words, a range and a piece")
lst = ts.listing()
ok(lst["layer"] == 6 and [p["piece"] for p in lst["pieces"]] == list(ts.PIECES), "listed by piece: a card each")

print("2. only your app's button, checked first")
# Dec 6: 6.2's hit lines went with scheduling; these checks use 6.4's fade instead
ok(raises(lambda: ts.save({"area.half_life_days": 15}, door="gemini"), "not_allowed"), "Gemini can't save")
ok(raises(lambda: ts.save({"area.half_life_days": 999}, door="app_button"), "out_of_range"), "out of range refused")
ok(raises(lambda: ts.save({"unlock.speak_up.days": 21}, door="app_button"), "unknown"),
   "a retired unlock line can't be saved")
ok(raises(lambda: ts.save({"area.half_life_days": "15"}, door="app_button"), "bad_value"), "text isn't a number")
ok(raises(lambda: ts.save({"area.half_life_days": 15, "nope": 1}, door="app_button"), "unknown"),
   "one bad name refuses the whole save")
ok(not os.path.exists(ts.path()), "nothing was saved")
ok(raises(lambda: ts.save({"sat.quiet_weight": 0.25}, door="app_button"), "unknown"), "the retired quiet weight can't be saved")
ok(raises(lambda: ts.save({"sat.words_weight": 0.25}, door="app_button"), "unknown"), "the retired words weight can't be saved")
r = ts.save({"area.half_life_days": 15, "sat.half_life_days": 20}, door="app_button", note="looser")
ok(sorted(c["what"] for c in r["changes"]) == ["area.half_life_days", "sat.half_life_days"], "two changes saved")
ok(ts.area_tune()["half_life_days"] == 15.0 and ts.sat_tune()["half_life_days"] == 20.0, "Step 6 reads them")
ok(list(ts.LOCKED).count("only_your_corrections") == 1 and "only_her_misses" not in ts.LOCKED,
   "the locked line now says only your corrections count (D2)")
ok(not any(w in " ".join(sum(ts.NOTES.values(), []) + [t for t, _ in ts.PIECES.values()] + [a for _, a in ts.PIECES.values()]
                         + [s_["words"] for s_ in ts.SETTINGS.values()]).lower()
           for w in ("quiet", "good plan", "late leaving", "scheduler", "outages are chance", "thanks and praise count",
                     "satisfaction")),
   "the 6.3 and 6.4 card text says only what is scored now (D2, D3)")
ok("makes things up" in " ".join(ts.NOTES["6.3"]) and "prompts and rules" in " ".join(ts.NOTES["6.3"]),
   "6.3 says it scores making things up and following her prompts and rules")

print("3. locked")
for name in list(ts.LOCKED) + list(tr.HARD_LIMITS):
    ok(raises(lambda n=name: ts.save({n: 1}, door="app_button"), "locked"), "%s is locked" % name)
ok(raises(lambda: ts.save({"unlock.spend_money.trust": 0.5}, door="app_button"), "locked"),
   "a hard limit can't sneak in as an unlock line")

print("4. values that must fit together")
ok(raises(lambda: ts.save({"flag.clear": 0.6}, door="app_button"), "bad_range"), "flag must clear higher")
ok(raises(lambda: ts.save({"area.floor": 0.75}, door="app_button"), "bad_range"), "floor under the flag line")
ok(not hasattr(ts, "trust_tune") and not hasattr(ts, "unlock_lines"), "nothing reads a trust tune or unlock lines")

print("5. reset and log")
ts.save({"flag.below": 0.6}, door="app_button")
r = ts.reset("piece:6.4", door="app_button")
ok([c["what"] for c in r["changes"]] == ["area.half_life_days"], "reset one piece: only its values go back")
ok(ts.effective()["values"]["flag.below"] == 0.6, "the others stay")
ok(raises(lambda: ts.reset("piece:9.9", door="app_button"), "unknown"), "no such piece")
ts.reset("all", door="app_button")
ok(not os.path.exists(ts.path()) and not ts.effective()["changed"], "reset all: the file is gone, code's values")
h = ts.history(10)
ok(len(h) == 4 and h[-1]["note"] == "looser"
   and {c["what"]: c["old"] for c in h[-1]["changes"]}["area.half_life_days"] == 7.0, "every save and reset logged")

print("6. a broken file")
with open(ts.path(), "w") as f:
    f.write("{nope")
e = ts.effective()
ok(e["values"] == ts.defaults() and e["problems"], "broken file: code's values, with a note: %s" % e["problems"][0])
with open(ts.path(), "w") as f:
    json.dump({"version": 1, "changes": {"flag.clear": 0.5}}, f)
ok(ts.effective()["values"] == ts.defaults() and ts.effective()["problems"], "a saved value that doesn't fit: code's")

print("7. saved edits to retired settings are skipped")
with open(ts.path(), "w") as f:
    json.dump({"version": 1, "changes": {"unlock.speak_up.trust": 0.65, "unlock.small_moves.days": 40,
                                         "trust.start": 0.3, "trust.hit.arrive": 2.0, "flag.below": 0.6,
                                         "sat.words_weight": 0.5, "sat.half_life_days": 40}}, f)
e = ts.effective()
ok(e["changed"] and not e["problems"], "an old file with retired edits still loads, with no problem noted")
ok(e["values"]["flag.below"] == 0.6 and e["values"]["sat.half_life_days"] == 40.0 and "sat.words_weight" not in e["values"],
   "the other edits still apply; a saved words weight is skipped")
ok(not any(k.startswith(("trust.", "unlock.")) for k in e["values"]), "the retired ones are skipped")
r = ts.save({"area.penalty": 0.2}, door="app_button")
ok([c["what"] for c in r["changes"]] == ["area.penalty"] and ts.effective()["values"]["flag.below"] == 0.6,
   "a new save keeps the other edits")

print("8. an older saved file with the retired quiet weight")
import json as _json  # noqa: E402
with open(ts.path(), "w") as _f:   # an older file that still has the quiet weight in it
    _json.dump({"version": ts.VERSION, "changes": {"sat.quiet_weight": 0.25, "area.half_life_days": 15}}, _f)
ch_, prob_ = ts.overrides()
ok(ch_ == {"area.half_life_days": 15.0} and prob_ is None,
   "an old saved quiet weight is skipped; the rest of your changes still load")
os.remove(ts.path())
print("\n%d checks passed" % COUNT["n"])
