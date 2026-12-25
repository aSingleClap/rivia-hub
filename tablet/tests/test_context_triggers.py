"""Context awareness Phase A end to end (Claude Code, Dec 19): the REAL rivia_context, rivia_triggers, switches and
talk queue together. A phone presence change is recorded, a 'change' trigger fires, and its topic lands in her real
talk queue; the situation line reaches her memory block; everything stays under a throwaway RIVIA_DIR."""
import os
import sqlite3
import tempfile
from pathlib import Path

tmp = tempfile.TemporaryDirectory()
home = Path(tmp.name)
data = home / "rivia"
os.environ.update(
    HOME=str(home),
    RIVIA_HOME=str(home),
    RIVIA_DIR=str(data),
    RIVIA_DOTDIR=str(home / ".rivia"),
    RIVIA_DB=str(home / "auth.db"),
    RIVIA_ADMIN_TOKEN_PATH=str(home / "admin.token"),
    RIVIA_SIGNIN_CHECK="0",
    RIVIA_GOOGLE_TOKEN_PATH=str(home / ".rivia" / "google_token.json"),
)
os.environ.pop("RIVIA_CONNECTORS_DIR", None)
os.environ.pop("RIVIA_APPS_DIR", None)

import _paths  # noqa: E402

_paths.add_code_to_path()

import rivia_context as context  # noqa: E402
import rivia_memory_app as mapp  # noqa: E402
import rivia_routines as routines  # noqa: E402
import rivia_toggles as toggles  # noqa: E402
import rivia_triggers as trg  # noqa: E402

COUNT = {"n": 0}


def ok(cond, label):
    assert cond, label
    COUNT["n"] += 1
    print("  ok ·", label)


ok(toggles.runs("ctx") and toggles.runs("ctx.presence") and toggles.runs("triggers"),
   "the real ctx, ctx.presence and triggers switches exist and default on")
ok(context.trigger_level() == 1 and trg.get_level() == 1, "the ladder starts at level 1, read by the tablet itself")

T0 = 1797800000.0   # a fixed moment; routines and context take now explicitly
tid = trg.add("Stretch", "change", {"signal": "headphones", "to": True, "for_min": 0},
              "Remind him to stretch", author="jordan", status="active", now=T0 - 3600)["id"]

routines.set_presence(live=False, audio_on=False, headphones=False, now=T0)   # first sight: seeds, no event
routines.set_presence(live=False, audio_on=True, headphones=True, now=T0 + 30)  # a real change -> fires


def queue():
    con = sqlite3.connect(routines.db_path())
    try:
        return con.execute("select topic, why, source, source_id from talk_queue order by id").fetchall()
    except sqlite3.OperationalError:
        return []
    finally:
        con.close()


q = queue()
ok(q == [("Remind him to stretch", "trigger: Stretch", "routine", "trigger:%d" % tid)],
   "headphones on -> the trigger fires once into her real talk queue: %s" % q)
routines.set_presence(live=False, audio_on=True, headphones=True, now=T0 + 60)
ok(len(queue()) == 1, "the same state again is not a change: no second firing")

line = context.situation_line(T0 + 60)
ok(line.startswith("Right now: ") and "headphones on" in line and len(line.removesuffix(context.TOWN_HINT)) <= 240, "situation line: %s" % line)
ok(mapp._situation_line(T0 + 60) == line and line.endswith(context.TOWN_HINT), "the memory block gets the same line, to its end")

toggles.set_switch("ctx", False, door="app_button")
ok(context.situation_line(T0 + 60) == "" and mapp._situation_line(T0 + 60) == "", "ctx off: no line")
routines.set_presence(live=False, audio_on=True, headphones=False, now=T0 + 90)
ok(len(queue()) == 1, "ctx off: nothing recorded, nothing fires")
toggles.set_switch("ctx", True, door="app_button")

ok((data / "context" / "context.db").is_file() and (data / "context" / "triggers.db").is_file(),
   "context.db and triggers.db live under the throwaway RIVIA_DIR's context/ folder")
# Phase B end to end (Dec 19): a named place, an arrive trigger, and the S5 driving rule through the real modules.
import rivia_speak as speak  # noqa: E402
for sw in ("ctx.location", "ctx.motion"):
    toggles.set_switch(sw, True, door="app_button")
T1 = T0 + 3600
context.update_places({"action": "add", "name": "Home", "lat": 40.27, "lon": -76.88, "radius_m": 100},
                      door="app_button", now=T1)
home = context.places_screen(door="app_button", now=T1)["places"][0]["id"]
gid = trg.add("Home", "arrive", {"place_id": home}, "Ask how the drive was", author="jordan", status="active",
              now=T1)["id"]
before = len(queue())
context.record_sense({"readings": [{"kind": "geofence", "at": T1 + 60, "place_id": home, "transition": "enter"}]},
                     door="app_button", now=T1 + 60)
q = queue()
ok(len(q) == before + 1 and q[-1] == ("Ask how the drive was", "trigger: Home", "routine", "trigger:%d" % gid),
   "arriving at a named place fires its arrive trigger: %s" % (q[-1:],))
ok("at Home" in context.situation_line(T1 + 60), "the situation line names the place: %s" % context.situation_line(T1 + 60))
context.record_sense({"readings": [{"kind": "activity", "at": T1 + 120, "type": "in_vehicle", "transition": "enter"}]},
                     door="app_button", now=T1 + 120)
routines.set_presence(live=False, audio_on=False, headphones=False, now=T1 + 120)
ok(speak.may_speak(T1 + 120)["mode"] == "wait", "driving without headphones or car audio: she waits (S5)")
print("\n%d checks passed" % COUNT["n"])
