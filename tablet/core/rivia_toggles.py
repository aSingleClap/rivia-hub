# rivia_toggles.py: the layer and piece switches the tablet itself checks (Jordan, Nov 24: "Toggles first").
#
# Built from server-proposal.md, server-proposal-layer8.md and BUILD.md (Nov 24). The tablet owns the switches, so a
# switch can stop work that runs on the tablet (the minute loop, Steps 5 and 6 scoring, Step 7's read and Flash call,
# Step 8's would-be style), not only hide a card on the phone.
#
#   ~/rivia/toggles.json        only Jordan's choices, on top of the code's defaults (nothing computed is saved)
#   ~/rivia/toggles_edits.jsonl one line per change: who, what, old, new, when, optional note
#
# Rules:
#   - Checked at run time: every switch is read each time its work would run, so OFF takes effect on the next tick or
#     message with no restart. state, why, off_by_parent, off_by_env, waiting and would_also_turn_off are worked out
#     on every read and never saved, so turning a parent back on restores each dependent to Jordan's last setting.
#   - No file = exactly today's behavior. A broken or half-written file falls back to the code's defaults and says so
#     in "problems".
#   - Env flags stay a master off for their own piece only (RIVIA_BODY_COLLECTOR, RIVIA_BODY_SHADOW,
#     RIVIA_PLAN_SHADOW, RIVIA_TRUST_SHADOW, RIVIA_DRIFT_WEEKLY). Changing one still needs a restart.
#   - OFF pauses work. Nothing here deletes or clears a table.
#   - Writes: temp file in the same folder, fsync, os.replace, then append the log line. Only the app's button
#     (door "app_button") can change a switch. Never an MCP tool on any door; the route lives in rivia_toggles_app.
#   - Standard library only at import time: the collector loads this, and its test checks it pulls in no sign-in,
#     tool or emotion-button code. Step 7's reading settings are imported only when the Flash switch is read or set.
import json
from functools import lru_cache
import os
import time

VERSION = 1
FILE_NAME = "toggles.json"
LOG_NAME = "toggles_edits.jsonl"
WRITE_DOORS = ("app_button",)
NOTE_MAX = 200

# Pieces in screen order (Layers 1 to 9). Fields: id, layer, step, title, where ("tablet" or "phone"), kind
# ("switch", "phone", "nothing", "always_on"), default (switches only), env (a master-off flag), needs [(id, kind)],
# why (fixed line for a non-switch row, or None).
P = []


def _p(id_, layer, step, title, kind="nothing", needs=(), default=None, env=None, where="tablet", why=None):
    P.append({"id": id_, "layer": layer, "step": step, "title": title, "kind": kind, "needs": list(needs),
              "default": default, "env": env, "where": where, "why": why})


H, S = "hard", "soft"
GUARD = "Always on: a safety rule, never switched off."

# Layer 1: her emotion
_p("l1", 1, None, "Layer 1: Her emotion", "switch", default=True)
_p("l1.1", 1, "1.1", "1.1 Emotion state", needs=[("l1", H)])
_p("l1.2", 1, "1.2", "1.2 Mood limits", "always_on", why=GUARD)
_p("l1.3", 1, "1.3", "1.3 Reference points", needs=[("l1", H)])
_p("l1.4", 1, "1.4", "1.4 Labels", needs=[("l1", H)])
_p("p1.5", 1, "1.5", "1.5 Manual mood dial", "phone", needs=[("l1", H)], where="phone")
_p("l1.6", 1, "1.6", "1.6 Mood line for Gemini", needs=[("l1", H)],
   why="Live: the app gets it from GET /phone/v1/turn/context. Follows Layer 1's switch; going back to shadow is "
       "a hand edit in the code, not a switch in the app.")
_p("l1.7", 1, "1.7", "1.7 Change log", "always_on", why=GUARD)
_p("l1.8", 1, "1.8", "1.8 Acceptance checks", needs=[("l1", H)])

# Layer 2: mood and baseline
_p("l2", 2, None, "Layer 2: Mood and baseline", "switch", needs=[("l1", H)], default=True)
_p("l2.1", 2, "2.1", "2.1 Mood and baseline layers", needs=[("l2", H)])
_p("l2.2", 2, "2.2", "2.2 Fading", needs=[("l2", H)],
   why="Worked out on read from the time since the last change; pausing it would make her jump when it came back.")
_p("l2.3", 2, "2.3", "2.3 Labels against her normal", needs=[("l2", H)])
_p("p2.4", 2, "2.4", "2.4 Mood & baseline controls", "phone", needs=[("l2", H)], where="phone")
_p("l2.5", 2, "2.5", "2.5 Fade log", needs=[("l2", H)])
_p("l2.6", 2, "2.6", "2.6 Baseline research", needs=[("l2", H)])
_p("l2.7", 2, "2.7", "2.7 Drift limits", "always_on", why=GUARD)
_p("l2.8", 2, "2.8", "2.8 Weekly update check", "switch", default=False, env="RIVIA_DRIFT_WEEKLY")
_p("l2.9", 2, "2.9", "2.9 Merge checks", needs=[("l2", H)])

# Layer 3: reactions (Step 3, shadow). l3 gates the code-event tick, the Flash event menu and rewording;
# RIVIA_APPRAISAL_SHADOW stays the env master off for the tick (checked where the tick runs).
_p("l3", 3, None, "Layer 3: Reactions", "switch", default=True)
_p("l3.1", 3, "3.1", "3.1 Events", needs=[("l3", H)],
   why="Code events once a minute (RIVIA_APPRAISAL_SHADOW=0 turns them off); message events ride in the Flash read.")
_p("l3.2", 3, "3.2", "3.2 Set pushes", needs=[("l3", H)])
_p("l3.3", 3, "3.3", "3.3 Limit", needs=[("l3", H)])
_p("l3.4", 3, "3.4", "3.4 Reading your message", needs=[("l3", H), ("l7", H), ("l7.1.flash", H)],
   why="Message events ride in Step 7's Flash read.")
_p("l3.5", 3, "3.5", "3.5 Caution flags", needs=[("l3", H)])
_p("l3.6", 3, "3.6", "3.6 Rewording", "switch", needs=[("l3", H), ("l7.1.flash", H)], default=True)
_p("l3.7", 3, "3.7", "3.7 Tone limits", needs=[("l3.6", H)])
_p("l3.8", 3, "3.8", "3.8 Fact check", "always_on", why=GUARD)
_p("l3.9", 3, "3.9", "3.9 Adjust values", needs=[("l3", H)])

# Layer 4: her body
_p("l4.collect", 4, "4.1", "4.1 to 4.3 Collecting health signals", "switch", default=True,
   env="RIVIA_BODY_COLLECTOR")
_p("l4.2", 4, "4.2", "4.2 Once-a-minute reading", needs=[("l4.collect", H)])
_p("l4.3", 4, "4.3", "4.3 Her normal ranges", needs=[("l4.collect", H)])
_p("l4.dials", 4, "4.4", "4.4 to 4.6 Stress and confidence dials", "switch", needs=[("l4.collect", H)],
   default=True, env="RIVIA_BODY_SHADOW")
_p("l4.5", 4, "4.5", "4.5 Confidence", needs=[("l4.dials", H)])
_p("l4.6", 4, "4.6", "4.6 Body cap", needs=[("l4.dials", H)])
_p("l4.7", 4, "4.7", "4.7 Never push harder", "always_on", why=GUARD)
_p("l4.8", 4, "4.8", "4.8 Health check tool", "switch", needs=[("l4.collect", S)], default=True)
_p("l4.9", 4, "4.9", "4.9 Shadow mode", why="Live since Dec 4 (the switch below); the dials are still logged as before.")
_p("l4.live", 4, "4.9", "4.9 Live: the tablet's health moves her mood", "switch", needs=[("l4.dials", H)], default=True)

# Layer 5: progress trend
_p("l5", 5, None, "Layer 5: Progress trend", "switch", default=True, env="RIVIA_PLAN_SHADOW")
_p("l5.1", 5, "5.1", "5.1 Daily score (chat days)", needs=[("l5", H)])
_p("l5.2", 5, "5.2", "5.2 Daily gap", needs=[("l5", H)])
_p("l5.3", 5, "5.3", "5.3 Trend", needs=[("l5", H)])
_p("l5.4", 5, "5.4", "5.4 Trend mood", needs=[("l5", H)])
_p("l5.5", 5, "5.5", "5.5 Goal limits and hard ceilings", "always_on", why=GUARD)
_p("l5.6", 5, "5.6", "5.6 Shadow mode", why="Live since Dec 4 (the switch below); the trend is still logged as before.")
_p("l5.live", 5, "5.6", "5.6 Live: her progress trend moves her mood", "switch", needs=[("l5", H)], default=True)
_p("l5.7", 5, "5.7", "5.7 Adjust values", needs=[("l5", H)])

# Layer 6: trust
# Dec 7 (refactor piece 3e, D3): the switch for Layer 6's minute tick, kept under its old id so saved switch state still
# applies. It was step 6.2 ("Scoring her days"), which went with scheduling, and it waited softly on Layer 5 only for
# 6.2's plan_days; the tick reads nothing from Layer 5 now. Jordan: what's scored now is how much she hallucinates and
# how well she follows her prompts and rules.
_p("l6.score", 6, "6.3", "Scoring hallucinations and rule-following", "switch", default=True, env="RIVIA_TRUST_SHADOW")
_p("l6.words", 6, "6.3", "Your words copy", "switch", default=True)
_p("p6.3.thumbs", 6, "6.3", "Thumbs on her replies", "phone", where="phone")
_p("l6.4", 6, "6.4", "6.4 Area confidence", needs=[("l6.score", H)])
_p("l6.5", 6, "6.5", "6.5 Double-check flags", needs=[("l6.score", H)])
# 6.6 Earned trust and 6.7 Unlocks: retired Dec 7 (refactor piece 3b); the skill tree replaced them.
_p("l6.8", 6, "6.8", "6.8 Off switch", "always_on", why=GUARD)
_p("l6.9", 6, "6.9", "6.9 Shadow mode", why="Live since Dec 4 (the switch below): what you've stepped her up to applies.")
_p("l6.live", 6, "6.9", "6.9 Live: skills you've stepped up apply", "switch", needs=[("l6.score", H)], default=True)

# Layer 7: reading you
_p("l7", 7, None, "Layer 7: Reading you", "switch", default=True)
_p("l7.1.flash", 7, "7.1", "7.1 Flash read", "switch", needs=[("l7", H)], default=True)
_p("l7.2", 7, "7.2", "7.2 Situations from your calendar", "switch", needs=[("l7", H)], default=True)
_p("l7.3", 7, "7.3", "7.3 Your normal", needs=[("l7", H)])
_p("l7.4", 7, "7.4", "7.4 Reading against your normal", needs=[("l7", H)])
_p("l7.7", 7, "7.7", "7.7 Pattern guesses", "switch", needs=[("l7", H)], default=True)
_p("l7.8", 7, "7.8", "7.8 Ask, adjust or leave it", "switch", needs=[("l7", H)], default=True)
_p("l7.9", 7, "7.9", "7.9 Second opinion", needs=[("l7.1.flash", H)], why="Part of the Flash read")
_p("l7.10", 7, "7.10", "7.10 Her mood colors her read", "switch", needs=[("l7", H), ("l2", H)], default=True)
_p("l7.11", 7, "7.11", "7.11 Adjust values", needs=[("l7", H)])

# Layer 8: how she sounds (server-proposal-layer8.md)
_p("l8", 8, None, "Layer 8: How she sounds", "switch", default=True,
   needs=[("l7", H), ("l1", S), ("l2", S), ("l4.collect", S), ("l7.1.flash", S), ("l7.2", S)])
_p("l8.1", 8, "8.1", "8.1 Your energy", needs=[("l8", H)])
_p("l8.2", 8, "8.2", "8.2 Steady, then calmer", needs=[("l8.1", H)])
_p("l8.2b", 8, "8.2b", "8.2b Warmth", needs=[("l8", H)])
_p("l8.3", 8, "8.3", "8.3 Style", needs=[("l8", H)])
_p("l8.4", 8, "8.4", "8.4 Strength", needs=[("l8.3", H)])
_p("l8.6", 8, "8.6", "8.6 Banter", needs=[("l8", H)],
   why="Cursing is a value in this step's Adjust values (off unless you turn it on).")
_p("l8.7", 8, "8.7", "8.7 Learning from your reactions", needs=[("l8", H)],
   why="Learns while 8.10 sends her style; nothing to learn when it's off.")
_p("l8.8", 8, "8.8", "8.8 Joke cooldown", needs=[("l8", H)], why="Filled only once Step 3 styles her replies.")
_p("l8.9", 8, "8.9", "8.9 Pushback guard", "always_on", why=GUARD)
# Dec 4 (Jordan: "Lets just build the layers"): Layer 8 goes live through her instructions, beside the mood line,
# instead of the parked rewording pass. Off: the style is worked out and logged only, as before.
_p("l8.line", 8, "8.10", "8.10 Style in her instructions", "switch", needs=[("l8", H)], default=True)

# Memory suite: the Day Log (Memory spec, Jordan Dec 3: "Yes"; named "Day Log" Dec 4, "name it something
# appropriate"). Its id stays l9 and it sits at layer 9 only so the switch code treats it like the others; the app
# shows it on the Memory Suite screen, not with the Personality Suite's layers. The dream (M3/M4) and recall (M5) add
# their own pieces when built. Off by default: installing it saves nothing until Jordan switches it on himself.
# RIVIA_MEMORY_LOG=0 is the env master off on top of that.
_p("l9", 9, None, "Day Log", "switch", needs=[("l6.words", H)], default=False, env="RIVIA_MEMORY_LOG")
_p("l9.1", 9, "9.1", "Today's chat, kept until the dream", needs=[("l9", H)],
   why="Your typed messages and her replies, kept in today.db for one day, never backed up to Drive.")
# Memory M3 (Jordan, Dec 4: "work on M3"): the nightly dream, in shadow. It writes only a dream report and what it
# would have saved; no memories, no clearing. RIVIA_DREAM=0 is the env master off (and stops its timer at restart).
_p("l9.dream", 9, "9.2", "Dream", "switch", needs=[("l9", H)], default=True, env="RIVIA_DREAM")
# M4 to M6 (Jordan, Dec 4: "Yes go ahead with all of it"). 9.4 stays off until Jordan flips it after a dream report.
_p("l9.recall", 9, "9.3", "Recall in her replies", "switch", needs=[("l9", H)], default=True)
_p("l9.dream_live", 9, "9.4", "Dream saves memories and clears the day", "switch", needs=[("l9.dream", H)],
   default=False)
# Dec 4 (Jordan: "Set it up now so it's ready ... one of the fast smaller models not the 3b"): a 36 MB local embedding
# model finds memories by meaning, not only by shared words. Off: word matching only.
_p("l9.meaning", 9, "9.5", "Search memories by meaning", "switch", needs=[("l9.recall", H)],
   default=True)
# T186 (Dec 22): Codex's adaptive memory and personality layer. Off by default; app-only switch;
# RIVIA_ADAPTIVE_MEMORY=0 forces it off.
_p("l9.adaptive", 9, "9.6", "Adaptive memory", "switch", needs=[("l9.recall", H)],
   default=False, env="RIVIA_ADAPTIVE_MEMORY")

_p("speak.on_own", 10, None, "Speak on her own", "switch", default=True)
_p("agent.jobs.on", 10, None, "Coding helpers", "switch", default=False)
# Dec 19 (Jordan: context awareness, decisions 58-60): sensing and triggers, each with its own switch (S3).
_p("ctx", 10, None, "Know where you are and what you're doing", "switch", default=True)
_p("ctx.presence", 10, None, "Phone state", "switch", needs=[("ctx", H)],
   default=True)
_p("triggers", 10, None, "Triggers", "switch", needs=[("ctx", H)], default=True)
# Dec 19 (Phase B, decision 61): off until Jordan turns each on in the app's Sensing screen, after the permission.
_p("ctx.location", 10, None, "Location and places", "switch", needs=[("ctx", H)], default=False)
_p("ctx.wifi", 10, None, "Wi-Fi network", "switch", needs=[("ctx", H)], default=False)
_p("ctx.motion", 10, None, "Driving and walking", "switch", needs=[("ctx", H)], default=False)
# Wave 2 (Dec 22): notebooks on (they only read his own notebooks), health data and research off until he turns them on.
_p("notebooks", 10, None, "Notebooks", "switch", default=True)
_p("health.data.on", 10, None, "Health data", "switch", default=False)
_p("research.on", 10, None, "Deep research", "switch", default=False)

BY_ID = {p["id"]: p for p in P}
SWITCHES = [p["id"] for p in P if p["kind"] == "switch"]
DEFAULTS = {i: BY_ID[i]["default"] for i in SWITCHES}
FLASH = "l7.1.flash"           # writes through to Step 7's reading setting facts.flash_on (one value, not two)
RUNS = ("on", "waiting")       # states in which a piece's work runs


def _refresh():
    """Rebuild BY_ID, SWITCHES and DEFAULTS in place after adding or removing a layer-10 connector switch.
    Update each dict before deleting removed keys so a concurrent reader never sees a switch go missing."""
    new_by_id = {p["id"]: p for p in P}
    BY_ID.update(new_by_id)
    for gone in [k for k in list(BY_ID) if k not in new_by_id]:
        BY_ID.pop(gone, None)

    new_switches = [p["id"] for p in P if p["kind"] == "switch"]
    SWITCHES[:] = new_switches

    new_defaults = {i: new_by_id[i]["default"] for i in new_switches}
    DEFAULTS.update(new_defaults)
    for gone in [k for k in list(DEFAULTS) if k not in new_defaults]:
        DEFAULTS.pop(gone, None)
    _known_choices.cache_clear()


def add_connector_switch(name, title):
    """Register (or update) a layer-10 switch 'connector.<name>' (off by default, env RIVIA_CONNECTORS). Idempotent."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError("connector switch name must be a non-empty string")
    if not isinstance(title, str) or not title.strip():
        raise ValueError("connector switch title must be a non-empty string")
    pid = "connector.%s" % name
    piece = {
        "id": pid,
        "layer": 10,
        "step": None,
        "title": title,
        "kind": "switch",
        "needs": [],
        "default": False,
        "env": "RIVIA_CONNECTORS",
        "where": "tablet",
        "why": None,
    }
    for idx, existing in enumerate(P):
        if existing["id"] == pid:
            P[idx] = piece
            _refresh()
            return piece
    P.append(piece)
    _refresh()
    return piece


def remove_connector_switch(name):
    """Remove a layer-10 connector switch ('connector.<name>'). Used only by the connectors loader's cleanup."""
    pid = "connector.%s" % name
    before = len(P)
    P[:] = [p for p in P if not (p["id"] == pid and p["layer"] == 10)]
    if len(P) != before:
        _refresh()
        return True
    return False


def add_skill_switch(name, title):
    """Register (or update) a layer-10 switch 'skill.<name>' (off by default). Idempotent."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError("skill switch name must be a non-empty string")
    if not isinstance(title, str) or not title.strip():
        raise ValueError("skill switch title must be a non-empty string")
    pid = "skill.%s" % name
    piece = {
        "id": pid,
        "layer": 10,
        "step": None,
        "title": title,
        "kind": "switch",
        "needs": [],
        "default": False,
        "env": None,
        "where": "tablet",
        "why": None,
    }
    for idx, existing in enumerate(P):
        if existing["id"] == pid:
            P[idx] = piece
            _refresh()
            return piece
    P.append(piece)
    _refresh()
    return piece


def remove_skill_switch(name):
    """Remove a layer-10 skill switch ('skill.<name>'). Used only by the skillbook loader's cleanup."""
    pid = "skill.%s" % name
    before = len(P)
    P[:] = [p for p in P if not (p["id"] == pid and p["layer"] == 10)]
    if len(P) != before:
        _refresh()
        return True
    return False


def add_routine_switch(name, title):
    """Register (or update) a layer-10 switch 'routine.<name>' (off by default). Idempotent."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError("routine switch name must be a non-empty string")
    if not isinstance(title, str) or not title.strip():
        raise ValueError("routine switch title must be a non-empty string")
    pid = "routine.%s" % name
    piece = {
        "id": pid,
        "layer": 10,
        "step": None,
        "title": title,
        "kind": "switch",
        "needs": [],
        "default": False,
        "env": None,
        "where": "tablet",
        "why": None,
    }
    for idx, existing in enumerate(P):
        if existing["id"] == pid:
            P[idx] = piece
            _refresh()
            return piece
    P.append(piece)
    _refresh()
    return piece


def remove_routine_switch(name):
    """Remove a layer-10 routine switch ('routine.<name>'). Used only by the routines loader's cleanup."""
    pid = "routine.%s" % name
    before = len(P)
    P[:] = [p for p in P if not (p["id"] == pid and p["layer"] == 10)]
    if len(P) != before:
        _refresh()
        return True
    return False
def add_plugin_switch(name, title):
    """Register (or update) a layer-10 switch 'plugin.<name>' (off by default). Idempotent."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError("plugin switch name must be a non-empty string")
    if not isinstance(title, str) or not title.strip():
        raise ValueError("plugin switch title must be a non-empty string")
    pid = "plugin.%s" % name
    piece = {
        "id": pid,
        "layer": 10,
        "step": None,
        "title": title,
        "kind": "switch",
        "needs": [],
        "default": False,
        "env": None,
        "where": "tablet",
        "why": None,
    }
    for idx, existing in enumerate(P):
        if existing["id"] == pid:
            P[idx] = piece
            _refresh()
            return piece
    P.append(piece)
    _refresh()
    return piece


def remove_plugin_switch(name):
    """Remove a layer-10 plugin switch ('plugin.<name>'). Used only by the plugin loader's cleanup."""
    pid = "plugin.%s" % name
    before = len(P)
    P[:] = [p for p in P if not (p["id"] == pid and p["layer"] == 10)]
    if len(P) != before:
        _refresh()
        return True
    return False


# A skill or routine that a plugin OWNS (its "own" list; one owner only) runs only while that plugin is on. A piece a plugin
# merely lists is never gated. This only ever RESTRICTS: the piece's own switch, connector and rules still apply, and a
# plugin that is on turns nothing on. {piece id ("skill.x" / "routine.y"): [plugin switch ids]}, set by the plugin loader.
PLUGIN_GATES = {}


def set_plugin_gates(gates):
    """Replace the plugin gates (the plugin loader calls this on every load). Takes only ids that name a skill or routine
    switch and plugin switches; anything else is dropped."""
    new = {}
    for piece_id, plugin_ids in (gates or {}).items():
        if not (isinstance(piece_id, str) and piece_id.startswith(("skill.", "routine."))):
            continue
        keep = [g for g in plugin_ids if isinstance(g, str) and g.startswith("plugin.")]
        if keep:
            new[piece_id] = keep
    PLUGIN_GATES.clear()
    PLUGIN_GATES.update(new)


NOTES = {"l8": "Live through 8.10: the style for each reply goes to Gemini beside her mood line. The rewording "
               "pass (3.6) stays shadow.",
         "l3": "Live: your messages, her tool results and your thumbs nudge her real mood (at most 0.3 per "
               "message). Switch off to stop it; what she felt fades in about 30 minutes.",
         "l3.6": "Shadow: tries the rewording and keeps it for spot-checks; her real reply always stands.",
         "l9": "Keeps today's chat word for word in today.db until the nightly dream. Off pauses it; nothing is "
               "deleted.",
         "l9.dream": "Each night at 3:30 AM it writes a dream report. With 9.4 on it also saves her memories and "
                     "clears the day (kept 3 nights in the archive)."}


class ToggleError(Exception):
    def __init__(self, code, msg, status=400):
        super().__init__(msg)
        self.code = code
        self.status = status


# ---------- where things live ----------

def rivia_dir():
    return os.path.expanduser(os.environ.get("RIVIA_DIR", "~/rivia"))


def path():
    return os.path.join(rivia_dir(), FILE_NAME)


def log_path():
    return os.path.join(rivia_dir(), LOG_NAME)


# ---------- env flags (the same tests the modules use; test_toggles checks they agree) ----------

def _flag_on(name):
    return os.environ.get(name, "1").strip().lower() not in ("0", "false", "off", "no")


def env_allows(name):
    if name is None:
        return True
    if name == "RIVIA_DRIFT_WEEKLY":
        return os.environ.get(name, "") == "1"
    if name == "RIVIA_CONNECTORS":
        import rivia_connector_compat as compat
        return compat.env_enabled_allows(name)
    return _flag_on(name)


def _norm_switch_id(piece_id):
    if not isinstance(piece_id, str):
        return piece_id
    import rivia_connector_compat as compat
    return compat.switch_id_to_new(piece_id)


# ---------- Jordan's choices ----------

def _read_file_parts(contents=None):
    """(known_choices, unknown_choices, problem or None, file_broken).
    Missing file: no choices. Broken file, wrong shape, known non-switch/Flash entry, or non-bool value for
    a known id: falls back to code defaults with a plain problem. Unknown ids are ignored for state (with a
    plain note in problem) and kept in the file so saved connector switches survive when a connector isn't loaded."""
    try:
        if contents is None:
            with open(path()) as f:
                raw = json.load(f)
        else:
            raw = json.loads(contents)
    except FileNotFoundError:
        return {}, {}, None, False
    except (OSError, ValueError) as e:
        return {}, {}, "the switches file can't be read (%s), so every switch is at the code's default" % type(e).__name__, True
    if not isinstance(raw, dict) or raw.get("version") != VERSION or not isinstance(raw.get("choices"), dict):
        return {}, {}, "the switches file isn't in the right shape, so every switch is at the code's default", True
    import rivia_connector_compat as compat
    choices_raw = raw["choices"]
    known = {}
    unknown = {}
    for k, v in choices_raw.items():
        if compat.is_legacy_switch_id(k):
            nk = compat.switch_id_to_new(k)
            if nk in choices_raw:
                continue  # new key takes precedence when both are present
        else:
            nk = k
        if nk in BY_ID:
            if nk not in DEFAULTS or nk == FLASH or not isinstance(v, bool):
                return {}, {}, "the switches file has an invalid switch or a value that isn't on/off, so every " \
                               "switch is at the code's default", True
            known[nk] = v
        else:
            unknown[nk] = v
    problem = None
    if unknown:
        names = ", ".join(sorted(str(k) for k in unknown))
        problem = "the switches file has unknown switch id(s) (%s), which are ignored for now and kept in the file" % names
    return known, unknown, problem, False


@lru_cache(maxsize=2)
def _known_choices(contents, switches):
    # Same-size in-place writes can share even the nanosecond timestamps on
    # Android. Parse exactly the bytes just read and key on those bytes.
    known, _, problem, broken = _read_file_parts(contents)
    if broken:
        raise ValueError("retry uncached")
    return tuple(known.items()), problem


def _read_file():
    """({id: bool}, problem or None). Missing file: no choices. Broken file: no choices and a plain problem.
    Unknown ids are ignored for state (noted in problem) without resetting known switches."""
    import rivia_perf
    if rivia_perf.enabled():
        try:
            with open(path(), "rb") as f:
                pairs, problem = _known_choices(f.read(), tuple(SWITCHES))
            return dict(pairs), problem
        except FileNotFoundError:
            return {}, None
        except (OSError, ValueError):
            pass
    known, _unknown, problem, _broken = _read_file_parts()
    return known, problem


def _flash_value():
    """Step 7's facts.flash_on, the one value behind the 7.1 Flash switch. Never raises: on a problem, today's on."""
    try:
        import rivia_reading_settings as rs
        return bool(rs.effective()["values"].get("facts.flash_on", 1))
    except Exception:  # noqa: BLE001
        return True


def values(choices=None, flash=True, *, own_plugins=True):
    """{switch id: Jordan's saved setting or the code's default}. flash=False leaves the Flash switch out (it's read
    from Step 7's settings only when a state actually needs it)."""
    if own_plugins:
        import rivia_plugins
        own = rivia_plugins.own_switches()
    else:
        own = {}
    ch = _read_file()[0] if choices is None else choices
    out = {i: ch.get(i, DEFAULTS[i]) for i in SWITCHES if i != FLASH}
    out.update(own)
    if flash:
        out[FLASH] = _flash_value()
    return out


# ---------- states, worked out on every read ----------

def _title(i):
    return BY_ID[i]["title"]


def states(vals=None, only=None):
    """{id: (state, why)} for every piece, or for `only` and the parents it depends on. Never saved."""
    vals = values(flash=False, own_plugins=only is None or only.startswith("plugin.")) if vals is None else vals
    out = {}

    def value(i):
        if i not in vals:
            vals[i] = _flash_value() if i == FLASH else DEFAULTS.get(i, False)
        return vals[i]

    def st(i):
        if i in out:
            return out[i]
        p = BY_ID[i]
        hard = [n for n, k in p["needs"] if k == H]
        soft = [n for n, k in p["needs"] if k == S]
        if p["kind"] == "phone":
            r = ("phone", None)
        elif p["kind"] == "always_on":
            r = ("always_on", p["why"])
        elif p["kind"] == "nothing":
            r = ("nothing_to_switch", p["why"])
        elif not env_allows(p["env"]):
            r = ("off_by_env", "Off by env flag %s; needs a restart" % p["env"])
        else:
            down = [n for n in hard if st(n)[0] not in RUNS]
            gates = [g for g in PLUGIN_GATES.get(i, ()) if g in BY_ID]
            if down:
                r = ("off_by_parent", "Off because %s is off" % _title(down[0]))
            elif gates and not any(st(g)[0] in RUNS for g in gates):
                r = ("off_by_parent", "Off because the plugin %s is off" % _title(gates[0]))
            elif not value(i):
                r = ("off", None)
            else:
                waiting = [n for n in soft if st(n)[0] not in RUNS]
                if waiting:
                    r = ("waiting", "Waiting: %s is off%s" % (_title(waiting[0]), " (and more)" if len(waiting) > 1
                                                                                      else ""))
                else:
                    r = ("on", NOTES.get(i))
        out[i] = r
        return r

    if only is not None:
        only = _norm_switch_id(only)
    for p in ([BY_ID[only]] if only else P):
        st(p["id"])
    return out


def runs(piece_id):
    """True when the piece's work should run now. Never raises; on any problem, today's behavior (its default)."""
    piece_id = _norm_switch_id(piece_id)
    try:
        return states(only=piece_id)[piece_id][0] in RUNS
    except Exception:  # noqa: BLE001
        p = BY_ID.get(piece_id)
        return bool(p and p["default"] and env_allows(p["env"]))


def _dependents(i, kind=None):
    return [p["id"] for p in P for n, k in p["needs"] if n == i and (kind is None or k == kind)]


def _would_also(i, sts):
    """Hard dependents that are on now (phone pieces included), all the way down."""
    seen, todo, out = set(), [i], []
    while todo:
        cur = todo.pop(0)
        for d in _dependents(cur, H):
            if d in seen:
                continue
            seen.add(d)
            if sts[d][0] in RUNS or sts[d][0] == "phone":
                out.append(d)
                todo.append(d)
    return out


def view():
    """The full GET /phone/v1/screens/toggles body."""
    ch, problem = _read_file()
    vals = values(ch)
    sts = states(vals)
    pieces = []
    for p in P:
        i = p["id"]
        state, why = sts[i]
        switchable = p["kind"] in ("switch", "phone")
        pieces.append({
            "id": i, "layer": p["layer"], "step": p["step"], "title": p["title"], "where": p["where"],
            "switchable": switchable,
            "value": vals[i] if p["kind"] == "switch" else None,
            "state": state,
            "needs": [{"id": n, "kind": k} for n, k in p["needs"]],
            "needed_by": [{"id": q["id"], "kind": k} for q in P for n, k in q["needs"] if n == i],
            "why": why,
            "would_also_turn_off": _would_also(i, sts) if state in RUNS else [],
        })
    return {"ok": True, "version": VERSION, "note": None, "problems": [problem] if problem else [], "pieces": pieces}


# ---------- changing a switch ----------

def _atomic_write(obj):
    """Temp file in the same folder, fsync, os.replace. A crash before the replace leaves the old file whole."""
    os.makedirs(rivia_dir(), exist_ok=True)
    tmp = path() + ".tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f, indent=2, sort_keys=True)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path())
    _known_choices.cache_clear()
    try:  # make the rename itself durable where the platform allows it
        fd = os.open(rivia_dir(), os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


def _append_log(row):
    with open(log_path(), "a") as f:
        f.write(json.dumps(row, sort_keys=True) + "\n")
        f.flush()
        os.fsync(f.fileno())


def _note(note):
    if note is None:
        return None
    if not isinstance(note, str):
        raise ToggleError("bad_request", "note must be text")
    note = note.strip()
    if len(note) > NOTE_MAX:
        raise ToggleError("bad_request", "note is longer than %d characters" % NOTE_MAX)
    return note or None


def set_switch(piece_id, on, *, door, note=None, now=None):
    """Turn one switch on or off for Jordan. Raises ToggleError (status 400 or 409) and saves nothing on a refusal."""
    now = time.time() if now is None else now
    if door not in WRITE_DOORS:
        raise ToggleError("not_allowed", "only your app's button can change a switch", 403)
    if not isinstance(piece_id, str) or not isinstance(on, bool):
        raise ToggleError("bad_request", "send id (text) and on (true or false)")
    piece_id = _norm_switch_id(piece_id)
    note = _note(note)
    if piece_id.startswith("plugin."):
        import rivia_plugins
        import rivia_own_plugins as own

        current = rivia_plugins.own_switches()
        if piece_id in current:
            old = current[piece_id]
            try:
                own.app_change({"action": "switch", "name": piece_id[7:], "on": on}, door=door, now=now)
            except own.PluginError as exc:
                raise ToggleError(exc.reply["code"], str(exc), exc.status) from exc
            return {"changes": [] if old == on else [{"what": piece_id, "old": old, "new": on}]}
    p = BY_ID.get(piece_id)
    if p is None:
        raise ToggleError("unknown_id", "there's no piece called %s" % piece_id)
    if p["kind"] == "phone":
        raise ToggleError("phone_piece", "%s is switched on the phone" % p["title"])
    if p["kind"] != "switch":
        raise ToggleError("not_switchable", "%s can't be switched" % p["title"])
    if on:
        if not env_allows(p["env"]):
            raise ToggleError("env_off", "Off by env flag %s; needs a restart" % p["env"], 409)
        sts = states(only=piece_id)
        down = [n for n, k in p["needs"] if k == H and sts[n][0] not in RUNS]
        if down:
            raise ToggleError("parent_off", "Turn %s on first" % _title(down[0]), 409)
    if piece_id == FLASH:  # one value: Step 7's own reading setting, logged in its own edits file
        import rivia_reading_settings as rs
        old = _flash_value()
        if old != on:
            rs.save({"facts.flash_on": 1 if on else 0}, door=door, note=note, now=now)
        return {"changes": [] if old == on else [{"what": piece_id, "old": old, "new": on}]}
    ch, unknown, _problem, broken = _read_file_parts()
    old = ch.get(piece_id, DEFAULTS[piece_id])
    if old == on and not broken:
        if not on and piece_id in ("l7", "l7.8"):
            import rivia_checkin_proof
            rivia_checkin_proof.wipe(now)
        return {"changes": []}
    if on == DEFAULTS[piece_id]:
        ch.pop(piece_id, None)
    else:
        ch[piece_id] = on
    merged = dict(unknown)
    merged.update(ch)
    saved = {"version": VERSION, "choices": merged}
    if piece_id == "agent.jobs.on":
        import rivia_agent_jobs
        rivia_agent_jobs.save_switch(on, lambda: _atomic_write(saved))
    else:
        _atomic_write(saved)
    row = {"at": int(now), "who": door, "action": "set", "changes": [{"what": piece_id, "old": old, "new": on}],
           "note": note}
    _append_log(row)
    if not on and piece_id in ("l7", "l7.8"):
        import rivia_checkin_proof
        rivia_checkin_proof.wipe(now)
    if on and piece_id in ("l9", "l9.recall", "l9.meaning"):
        # Only an already-running index loop needs the wake. The core-only
        # settings CLI has no memory module on its import path.
        import sys
        wake = getattr(sys.modules.get("rivia_embed"), "request_index", None)
        if wake is not None:
            wake()
    return {"changes": row["changes"]}
