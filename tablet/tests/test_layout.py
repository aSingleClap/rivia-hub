"""Reorganize, step 2: the server code lives in core/, doors/, body/, mind/ and memory/.

Checks:
  1. Every rivia_*.py is in exactly one of the five folders (the planned one), or is rivia_server.py /
     rivia_paths.py at the top; no module file is left at the top level; baseline.py and prompts.json sit
     beside rivia_drift.py in mind/; each folder has a short README.md
  2. rivia_paths.add() is idempotent and puts CODE_ROOT and all five folders on sys.path
  3. `rivia_server` imports cleanly from tablet/ in a subprocess with no PYTHONPATH (rivia_paths does the
     work), RIVIA_DIR in a temp folder; the server is never started
  4. Every `python <folder>/rivia_x.py` in rivia.sh exists, no flat `python rivia_x.py` call is left (except
     the server), and rivia.sh puts the five folders on PYTHONPATH
  5. The ping door reads INSTALLED_COMMIT at CODE_ROOT, not in doors/
  6. Three read-only CLIs run the way rivia.sh runs them (cwd tablet/, rivia.sh's PYTHONPATH, temp RIVIA_DIR)

Throwaway temp dirs; never touches ~/rivia, ~/.rivia or live code.
    python test_layout.py
"""
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile

import _paths  # tests/_paths.py: the one place tests learn where the code is
_paths.add_code_to_path()

import rivia_paths  # noqa: E402

CODE = str(_paths.CODE)
TMP = tempfile.mkdtemp()


def ok(cond, label):
    assert cond, label
    print("  ok ·", label)


# ── 1. the layout ──
LAYOUT = {
    "core": ["rivia_perf", "rivia_store", "rivia_time", "rivia_tools", "rivia_toggles", "rivia_auth", "rivia_applogin",
             "rivia_google", "rivia_google_scripts", "rivia_script_guard", "rivia_gcal", "rivia_connectors", "rivia_appkit", "rivia_connector_settings", "rivia_connector_compat", "rivia_taint",
             "rivia_skillbook", "rivia_rules", "rivia_builder", "rivia_routines", "rivia_jobs", "rivia_speak", "rivia_context", "rivia_triggers", "rivia_followups", "rivia_activity",
             "rivia_approval_feed", "rivia_agent_pause", "rivia_agent_usage", "rivia_agent_risk", "rivia_agent_jobs",
             "rivia_handoff", "rivia_mail_watch", "rivia_mail_sort", "rivia_own_plugins", "rivia_plugins", "rivia_research", "rivia_history", "rivia_action_gate"],
    "doors": ["rivia_registry", "rivia_admin", "rivia_phone_paths", "rivia_ping_app", "rivia_turn_app",
              "rivia_appraisal_app", "rivia_connectors_app", "rivia_emotion_app", "rivia_memory_app", "rivia_progress_app",
              "rivia_reading_app", "rivia_style_app", "rivia_toggles_app", "rivia_trust_app", "rivia_agent_jobs_app", "rivia_speak_app", "rivia_triggers_app", "rivia_followups_app", "rivia_activity_app", "rivia_sense_app",
              "rivia_health_data_app", "rivia_import_app", "rivia_mail_app", "rivia_notebooks_app", "rivia_plugins_app",
              "rivia_projects_app", "rivia_research_app", "rivia_history_app", "rivia_routines_app", "rivia_gate_app", "rivia_hook_app"],
    "body": ["rivia_battery", "rivia_health", "rivia_body_signals", "rivia_body_collect", "rivia_body_shadow",
             "rivia_body_cap", "rivia_normal", "rivia_stress", "rivia_confidence", "rivia_caution", "rivia_live",
             "rivia_heat", "rivia_health_data"],
    "mind": ["rivia_emotion", "rivia_inject", "rivia_line_wait", "rivia_appraisal", "rivia_appraisal_settings",
             "rivia_expression", "rivia_reading", "rivia_checkin_proof", "rivia_reading_flash", "rivia_reading_settings", "rivia_style", "rivia_delivery",
             "rivia_style_settings", "rivia_trust", "rivia_trust_settings", "rivia_trust_shadow",
             "rivia_satisfaction", "rivia_area_confidence", "rivia_progress", "rivia_progress_settings",
             "rivia_trend", "rivia_trend_mood", "rivia_goal_limits", "rivia_model_limits", "rivia_usage",
             "rivia_skills", "rivia_drift", "rivia_drift_weekly"],
    "memory": ["rivia_memory", "rivia_dream", "rivia_embed", "rivia_embed_worker", "rivia_import", "rivia_notebooks", "rivia_projects"],
}
TOP = {"rivia_server.py", "rivia_paths.py"}

ok(tuple(LAYOUT) == rivia_paths.FOLDERS == _paths.FOLDERS == ("core", "doors", "body", "mind", "memory"),
   "rivia_paths, tests/_paths and this test still list exactly the five folders: %s" % (rivia_paths.FOLDERS,))
ok(os.path.abspath(rivia_paths.CODE_ROOT) == os.path.abspath(CODE), "rivia_paths.CODE_ROOT is the tablet/ folder")

where = {}  # file name -> folders it is in
for d in ("",) + rivia_paths.FOLDERS:
    for f in os.listdir(os.path.join(CODE, d)):
        if f.startswith("rivia_") and f.endswith(".py") and os.path.isfile(os.path.join(CODE, d, f)):
            where.setdefault(f, []).append(d or ".")
ok(len(where) >= 62, "found %d rivia_*.py files (>= 62)" % len(where))
dupes = {f: ds for f, ds in where.items() if len(ds) > 1}
ok(not dupes, "every rivia_*.py lives in exactly one place: %s" % dupes)
top = sorted(f for f, ds in where.items() if ds == ["."])
ok(set(top) == TOP, "at the top only rivia_server.py and rivia_paths.py: %s" % top)
top_py = sorted(f for f in os.listdir(CODE) if f.endswith(".py") and os.path.isfile(os.path.join(CODE, f)))
ok(set(top_py) == TOP, "no other module file (baseline.py included) is left at the top level: %s" % top_py)
for folder, mods in LAYOUT.items():
    have = sorted(f[:-3] for f, ds in where.items() if ds == [folder])
    ok(have == sorted(mods), "%s/ holds exactly its %d planned modules (got %s)" % (folder, len(mods), have))
placed = {f for f, ds in where.items() if ds != ["."]}
ok(placed == {m + ".py" for mods in LAYOUT.values() for m in mods},
   "every module in a folder is a planned one (no unplanned module): %s"
   % sorted(placed ^ {m + ".py" for mods in LAYOUT.values() for m in mods}))
ok(os.path.isfile(os.path.join(CODE, "mind", "baseline.py")) and os.path.isfile(os.path.join(CODE, "mind", "prompts.json"))
   and os.path.isfile(os.path.join(CODE, "mind", "rivia_drift.py")),
   "baseline.py and prompts.json sit beside rivia_drift.py in mind/")
for folder in rivia_paths.FOLDERS:
    readme = os.path.join(CODE, folder, "README.md")
    lines = [l for l in open(readme, encoding="utf-8").read().splitlines() if l.strip()] if os.path.isfile(readme) else []
    ok(3 <= len(lines) <= 7, "%s/README.md is there and short (%d lines)" % (folder, len(lines)))
    ok(not os.path.exists(os.path.join(CODE, folder, "__init__.py")),
       "%s/ is a plain folder on the path, not a package (names stay rivia_x, not %s.rivia_x)" % (folder, folder))

connectors_folder = os.path.join(CODE, "connectors")
ok(os.path.isdir(connectors_folder), "connectors/ folder exists at CODE_ROOT")
connectors_readme = os.path.join(connectors_folder, "README.md")
connectors_lines = [l for l in open(connectors_readme, encoding="utf-8").read().splitlines() if l.strip()] if os.path.isfile(connectors_readme) else []
ok(3 <= len(connectors_lines) <= 6, "connectors/README.md is present and 3-6 lines (%d lines)" % len(connectors_lines))
ok(not os.path.exists(os.path.join(connectors_folder, "__init__.py")), "connectors/ has no __init__.py")
ok("connectors" not in rivia_paths.FOLDERS and connectors_folder not in rivia_paths.dirs(),
   "connectors/ is NOT added to rivia_paths.FOLDERS or sys.path (loader imports by file path)")

skills_folder = os.path.join(CODE, "skills")
ok(os.path.isdir(skills_folder), "skills/ folder exists at CODE_ROOT")
skills_readme = os.path.join(skills_folder, "README.md")
ok(os.path.isfile(skills_readme) and os.path.getsize(skills_readme) > 0, "skills/README.md is present")
ok(not os.path.exists(os.path.join(skills_folder, "__init__.py")), "skills/ has no __init__.py")
ok("skills" not in rivia_paths.FOLDERS and skills_folder not in rivia_paths.dirs(),
   "skills/ is NOT added to rivia_paths.FOLDERS or sys.path")

routines_folder = os.path.join(CODE, "routines")
ok(os.path.isdir(routines_folder), "routines/ folder exists at CODE_ROOT")
routines_readme = os.path.join(routines_folder, "README.md")
ok(os.path.isfile(routines_readme) and os.path.getsize(routines_readme) > 0, "routines/README.md is present")
ok(not os.path.exists(os.path.join(routines_folder, "__init__.py")), "routines/ has no __init__.py")
ok("routines" not in rivia_paths.FOLDERS and routines_folder not in rivia_paths.dirs(),
   "routines/ is NOT added to rivia_paths.FOLDERS or sys.path")

# ── 2. rivia_paths.add() ──
saved = sys.path[:]
try:
    sys.path[:] = [p for p in sys.path if p not in rivia_paths.dirs()]
    rivia_paths.add()
    once = sys.path[:]
    rivia_paths.add()
    rivia_paths.add()
    ok(sys.path == once, "rivia_paths.add() is idempotent: calling it again changes nothing")
    want = [CODE] + [os.path.join(CODE, f) for f in rivia_paths.FOLDERS]
    ok(all(sys.path.count(d) == 1 for d in want), "CODE_ROOT and each folder are on sys.path exactly once")
    ok(sys.path[:6] == want, "CODE_ROOT and core/ doors/ body/ mind/ memory/ come first, in that order")
finally:
    sys.path[:] = saved
src_paths = open(_paths.src("rivia_paths.py"), encoding="utf-8").read()
imports = re.findall(r"^\s*(?:import|from)\s+(\w+)", src_paths, re.M)
ok(set(imports) <= {"os", "sys"}, "rivia_paths imports nothing but os and sys: %s" % imports)
ok(_paths.src("rivia_tools.py") == os.path.join(CODE, "core", "rivia_tools.py")
   and _paths.src("rivia_server.py") == os.path.join(CODE, "rivia_server.py"),
   "tests/_paths.src() finds a file in its folder or at the top")
ok(len(_paths.code_files()) >= 64 and os.path.join(CODE, "mind", "baseline.py") in _paths.code_files(),
   "tests/_paths.code_files() lists the modules in every folder (%d files)" % len(_paths.code_files()))

# ── 3. the server imports from tablet/ with no PYTHONPATH ──
# (rivia_server loads most modules inside main(), so the probe also imports one from each of doors/, mind/, memory/, body/)
srv = open(_paths.src("rivia_server.py"), encoding="utf-8").read()
first_import = re.search(r"^(?:import|from)\s+\S+.*$", srv, re.M).group(0)
ok(first_import.startswith("import rivia_paths; rivia_paths.add()"),
   "rivia_server.py's very first import is rivia_paths, then add(): %r" % first_import)
env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
env.update(RIVIA_DIR=os.path.join(TMP, "rivia"), RIVIA_DOTDIR=os.path.join(TMP, "dot"),
           RIVIA_DB=os.path.join(TMP, "auth.db"), RIVIA_JWT_KEY=secrets.token_hex(32), RIVIA_SIGNIN_CHECK="0",
           RIVIA_GOOGLE_TOKEN_PATH=os.path.join(TMP, "dot", "google_token.json"), PYTHONDONTWRITEBYTECODE="1")
os.makedirs(env["RIVIA_DOTDIR"], mode=0o700, exist_ok=True)
probe = ("import sys, json; import rivia_server, rivia_registry, rivia_admin, rivia_emotion, rivia_dream, rivia_body_collect; "
         "print(json.dumps({m: getattr(sys.modules[m], '__file__', None) for m in sys.modules "
         "if m.startswith('rivia') or m == 'baseline'}))")
r = subprocess.run([sys.executable, "-c", probe], cwd=CODE, env=env, capture_output=True, text=True, timeout=120)
ok(r.returncode == 0, "`import rivia_server` works from tablet/ without PYTHONPATH (%s)" % r.stderr[-600:])
loaded = json.loads(r.stdout.strip().splitlines()[-1])
ok(os.path.abspath(loaded["rivia_tools"]) == os.path.join(CODE, "core", "rivia_tools.py")
   and os.path.abspath(loaded["rivia_registry"]) == os.path.join(CODE, "doors", "rivia_registry.py"),
   "its imports come from the folders (rivia_tools from core/, rivia_registry from doors/)")
outside = {m: f for m, f in loaded.items() if f and not os.path.abspath(f).startswith(CODE + os.sep)}
ok(not outside, "every rivia module it loaded comes from this code folder: %s" % outside)
ok(not os.path.exists(os.path.join(TMP, "rivia", "server.pid")), "importing it starts nothing")

# ── 4. rivia.sh ──
sh = open(_paths.rivia_sh(), encoding="utf-8").read()
calls = re.findall(r"(?:\bpython3?|\"\$py\")\s+((?:core|doors|body|mind|memory)/rivia_\w+\.py)", sh)
ok(len(set(calls)) >= 11, "rivia.sh runs %d modules by folder: %s" % (len(set(calls)), sorted(set(calls))))
for c in sorted(set(calls)):
    ok(os.path.isfile(os.path.join(CODE, c)), "rivia.sh's %s exists" % c)
ok({"core/rivia_auth.py", "core/rivia_gcal.py", "mind/rivia_drift_weekly.py", "memory/rivia_dream.py",
    "body/rivia_body_shadow.py", "mind/rivia_progress.py", "body/rivia_body_collect.py", "mind/rivia_trust_shadow.py",
    "mind/rivia_reading.py", "mind/rivia_style.py", "mind/rivia_appraisal.py"} <= set(calls),
   "every rivia.sh CLI call names its new folder")
flat = [m for m in re.findall(r"(?:\bpython3?|\"\$py\")\s+(rivia_\w+\.py)", sh) if m != "rivia_server.py"]
ok(not flat, "no flat `python rivia_x.py` call is left (only the server's): %s" % flat)
ok("python rivia_server.py --public" in sh, "the server still starts as `python rivia_server.py` (the watchdog greps for it)")
ok('[ -f "$here/core/rivia_gcal.py" ]' in sh and '[ -f "$CODE/core/rivia_gcal.py" ]' in sh,
   "sched finds core/rivia_gcal.py next to the script or in $CODE")
fn = re.search(r"^code_pythonpath\(\) \{.*?^\}", sh, re.M | re.S)
ok(fn is not None and re.search(r'^code_pythonpath "\$CODE"$', sh, re.M),
   "rivia.sh sets PYTHONPATH in one place (code_pythonpath, called for $CODE at the top)")
pp_env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
pp = subprocess.run(["bash", "-c", fn.group(0) + '\ncode_pythonpath "$1"; printf %s "$PYTHONPATH"', "_", CODE],
                    env=pp_env, capture_output=True, text=True).stdout
ok(pp.split(":") == rivia_paths.dirs(), "rivia.sh's PYTHONPATH is the code folder and the five folders: %s" % pp)
pp_more = subprocess.run(["bash", "-c", fn.group(0) + '\ncode_pythonpath "$1"; printf %s "$PYTHONPATH"', "_", CODE],
                         env=dict(pp_env, PYTHONPATH="/x/old"), capture_output=True, text=True).stdout
ok(pp_more.split(":") == rivia_paths.dirs() + ["/x/old"], "it goes in front of a PYTHONPATH already set")

# ── 5. ping reads INSTALLED_COMMIT at the code root ──
import rivia_ping_app as papp  # noqa: E402
ok(os.path.abspath(papp.__file__) == os.path.join(CODE, "doors", "rivia_ping_app.py"), "the ping door lives in doors/")
ok(papp.COMMIT_PATH == os.path.join(rivia_paths.CODE_ROOT, "INSTALLED_COMMIT")
   and os.path.isfile(os.path.join(os.path.dirname(papp.COMMIT_PATH), "rivia_server.py")),
   "ping reads INSTALLED_COMMIT at CODE_ROOT, beside rivia_server.py, not in doors/")
commit_file = os.path.join(TMP, "INSTALLED_COMMIT")
with open(commit_file, "w") as f:
    f.write("0123456789abcdef\n")
ok(papp.read_commit(commit_file) == "0123456", "the reader itself is unchanged")

# ── 6. three read-only CLIs, run the way rivia.sh runs them ──
cli_env = dict(env, PYTHONPATH=pp, HOME=TMP, RIVIA_DIR=os.path.join(TMP, "cli-rivia"))
for args in (["body/rivia_body_collect.py", "show"], ["mind/rivia_progress.py"], ["memory/rivia_dream.py", "show"]):
    r = subprocess.run([sys.executable] + args, cwd=CODE, env=cli_env, capture_output=True, text=True, timeout=120)
    ok(r.returncode == 0, "`python %s` runs from tablet/ with rivia.sh's PYTHONPATH (%s)"
       % (" ".join(args), (r.stderr or r.stdout)[-400:]))
    try:
        json.loads(r.stdout)
        parsed = True
    except ValueError:
        parsed = False
    ok(parsed, "`python %s` prints its JSON" % " ".join(args))

print("test_layout: all ok")
