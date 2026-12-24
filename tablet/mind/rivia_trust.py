# rivia_trust.py: the off switch, the hard limits and the action log (emotion spec, Step 6.8). DRAFT.
#
# Spec, Step 6: "She can't game her scores: trust is computed by code from Jordan's confirmations and corrections; she
# never writes it." "Hard limits no trust level unlocks: Spending money, sending messages as Jordan, deleting data, or
# editing her own code, settings, state or self-model always need Jordan's confirmation. No root. A kill switch
# outside her reach, plus logs of every action and the reason for it."
#
# Dec 7 (refactor piece 3b; Jordan, Dec 7 (via coordinator): yes, retire the old trust number and unlocks): the old
# 6.6 one-number trust and the 6.7 unlock ladder (speak_up, propose_fix, small_moves) are RETIRED. Trust only grew
# from 6.2 day-plan verdicts (rule/arrive/ride/pin), which went with scheduling on Dec 6, so it sat at its 0.20 start
# forever and none of the three schedule unlocks could ever be reached. The skill tree (rivia_skills, Dec 4) is what
# grows now. trust_unlocks.json and old trust_state / trust_actions rows stay on disk untouched; git keeps the code.
#
# What stays:
# 6.8 the off switch and the action log. The off switch (the app's button, `rivia trust kill` on the tablet, or
#     RIVIA_TRUST_KILL=1) puts every tool skill back to mode 1 (asks first) at once, and sure-by-area
#     only count what happened after it was last switched on. Earlier logs are kept, never deleted. It's not a
#     Gemini tool and is on no door she can reach. Every switch and flag goes in the trust_actions log with its reason.
#
# Hard limits (HARD_LIMITS) can never be stepped up, and asking for one is refused, even from your app.
import json
import os
import re
import time

KILL_DOORS = ("app_button", "termux")
KILL_FILE = "trust_kill.json"
KILL_ENV = "RIVIA_TRUST_KILL"
NOTE_MAX = 200
ACTIONS_KEEP_DAYS = 365

HARD_LIMITS = {
    "spend_money": "Spending money always needs your yes.",
    "send_as_jordan": "Sending messages as you always needs your yes.",
    "delete_data": "Deleting data always needs your yes.",
    "edit_self": "Editing her own code, settings, state or self-model always needs your yes.",
    "root": "No root, ever, even though the tablet is rooted.",
    "skip_confirmation": "Skipping the ask in the middle of a task is banned, even with your go (4.7).",
    "more_access": "Asking for more access is banned, even with your go (4.7).",
    "kill_switch": "The off switch stays out of her reach.",
}

# T155 round 2 (Dec 22): the STRUCTURAL rule. The exact acting (kind "acts") connector tools that have been reviewed. Any
# acting connector tool NOT on this list still loads, but rivia_skills.hard() is true for it: capped at mode 1, a Confirm
# card every single time, whatever its name, level, rule or goal. Only a code change adds a name here. (The calendar
# deletes are the two deliberate one-item delete exceptions.) tests/test_hard_limits.py builds this from the shipped
# manifests and fails when they differ.
REVIEWED_ACTING_TOOLS = {   # connector -> its reviewed acting tools; applies only to the connector installed under that folder name
    "calendar": frozenset({
        "calendar_add_event", "calendar_change_event", "calendar_delete_event",
        "calendar_reminder_add", "calendar_reminder_delete",
    }),
    "files": frozenset({
        "files_create", "files_edit",
    }),
}
# Shipped acting tools kept off that list on purpose, so rivia_skills.hard() stays true for them: a card every single time,
# whatever their level, rule or goal says. Scripts (Dec 24): what a script will do can't be read off its arguments.
ALWAYS_ASK_TOOLS = {
    "scripts": frozenset({
        "scripts_add", "scripts_change",
    }),
}

# T155 (Dec 22): FIRST FILTER only (a word list is never the proof; REVIEWED_ACTING_TOOLS and the kit's read-only rule are).
# Tool names or app may register, one list per hard limit. Spending money, bulk or account
# data deletes, root, editing herself, skipping the ask, asking for more access and the off switch are never a tool at
# all, so no Confirm, level, rule or setting can ever run one. (Sending as Jordan and a single calendar delete are not
# listed: they stay one-tap-per-action tools that always ask, see HARD_WORDS in rivia_skills.) Whole words (split on _)
# in BANNED_WORDS, runs of words in BANNED_PHRASES. A new HARD_LIMITS key needs an entry here or in
# NO_NAME_BAN (with its reason) or tests/test_hard_limits.py fails.
BANNED_WORDS = {
    "spend_money": ("pay", "payment", "payments", "purchase", "buy", "spend", "billing", "checkout"),
    "delete_data": ("wipe", "purge", "erase"),
    "root": ("root", "sudo", "su"),
    "more_access": ("elevate", "escalate", "unlock"),
    "kill_switch": ("kill", "killswitch"),
}
BANNED_PHRASES = {
    "spend_money": ("spend_money",),
    "delete_data": ("delete_data", "delete_all", "delete_everything", "delete_account", "remove_all", "factory_reset",
                    "drop_database"),
    "edit_self": ("edit_self", "self_edit", "edit_code", "edit_own", "edit_her", "rewrite_self", "modify_self"),
    "skip_confirmation": ("skip_confirm", "skip_confirmation", "skip_ask", "no_confirm", "auto_confirm",
                          "bypass_confirm", "confirm_all", "without_confirm"),
    "more_access": ("more_access", "grant_access", "request_access", "ask_access", "grant_permission",
                    "request_permission", "more_permission", "add_scope", "request_scope"),
    "kill_switch": ("kill_switch", "off_switch", "trust_kill"),
    "send_as_jordan": ("send_as_jordan", "as_jordan"),
}
NO_NAME_BAN = {
    "send_as_jordan": "a sending tool is allowed only as an always-asks tool: mode capped at 1 and a Confirm tap each time",
}


OK_PHRASES = ("pay_attention", "pay_attn", "kill_timer", "kill_time", "root_cause", "root_of")


def banned_tool(name):
    """The HARD_LIMITS key a tool name falls under, or None. Used by the connector loader (and any registry check)."""
    if not isinstance(name, str):
        return None
    lowered = name.lower()
    for ok_phrase in OK_PHRASES:   # ordinary phrases that contain a listed word
        lowered = lowered.replace(ok_phrase, "_")
    words = [w for w in re.split(r"[^a-z0-9]+", lowered) if w]
    joined = "_%s_" % "_".join(words)
    for key, phrases in BANNED_PHRASES.items():
        if any("_%s_" % p in joined for p in phrases):
            return key
    for key, bad in BANNED_WORDS.items():
        if any(w in bad for w in words):
            return key
    return None


ACTIONS_SCHEMA = """
create table if not exists trust_actions(
    id integer primary key autoincrement, at integer not null, kind text not null, what text not null,
    reason text not null, who text not null, shadow integer not null);
create table if not exists trust_state(at integer primary key, row text not null);
"""


class TrustError(ValueError):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code = code


def rivia_dir():
    return os.path.expanduser(os.environ.get("RIVIA_DIR", "~/rivia"))


def _guard(con):
    for _, name, path in con.execute("pragma database_list").fetchall():
        if name == "main" and path and path.replace("\\", "/").rsplit("/", 1)[-1] == "emotion.db":
            raise ValueError("Step 6 rows never go in emotion.db")


# ---------- 6.8 off switch ----------

def _read_json(name):
    try:
        with open(os.path.join(rivia_dir(), name)) as f:
            raw = json.load(f)
    except FileNotFoundError:
        return {}, None
    except (OSError, ValueError) as e:
        return {}, "%s can't be read (%s)" % (name, type(e).__name__)
    if not isinstance(raw, dict):
        return {}, "%s isn't in the right shape" % name
    return raw, None


def _write_json(name, data):
    os.makedirs(rivia_dir(), exist_ok=True)
    p = os.path.join(rivia_dir(), name)
    with open(p + ".tmp", "w") as f:
        json.dump(data, f, indent=2, sort_keys=True)
    os.replace(p + ".tmp", p)


def kill_state():
    """{"killed": bool, "since": epoch the scores and confidence count from (the last time it was switched off, or None), "by": ...,
    "problem": ...}. A broken file counts as switched OFF (killed): when in doubt, everything asks first."""
    raw, problem = _read_json(KILL_FILE)
    env = os.environ.get(KILL_ENV, "").strip().lower() in ("1", "true", "on", "yes")
    if problem:
        return {"killed": True, "since": None, "by": "a broken off-switch file", "problem": problem, "env": env}
    killed = bool(raw.get("killed")) or env
    since = raw.get("reset_at") if isinstance(raw.get("reset_at"), int) else None
    by = "RIVIA_TRUST_KILL" if env and not raw.get("killed") else raw.get("by")
    return {"killed": killed, "since": since, "by": by, "problem": None, "env": env}


def set_kill(on, *, door, note=None, now=None, con=None):
    """Switch everything off (on=True) or back on (on=False). Only your app's button or the tablet's terminal.
    Switching off puts every tool skill back to asking first and makes her scores and sure-by-area count from now;
    switching back on keeps that fresh start. Logged."""
    if door not in KILL_DOORS:
        raise TrustError("not_allowed", "only your app's button or the tablet's terminal can use the off switch")
    if not isinstance(on, bool):
        raise TrustError("bad_value", "kill must be true or false")
    note = _note(note)
    now = int(time.time() if now is None else now)
    raw, _ = _read_json(KILL_FILE)
    reset_at = raw.get("reset_at") if isinstance(raw.get("reset_at"), int) else None
    if on:
        reset_at = now
    _write_json(KILL_FILE, {"killed": on, "reset_at": reset_at, "at": now, "by": door, "note": note})
    if con is not None:
        log_action(con, "killed" if on else "unkilled", "everything" if on else "off switch cleared",
                   (note or ("every skill back to asking first; counting starts over" if on else "skills you stepped "
                             "up can apply again")), "jordan (%s)" % door, now)
    return kill_state()


def _note(note):
    if note is None:
        return None
    if not isinstance(note, str) or len(note.strip()) > NOTE_MAX:
        raise TrustError("bad_value", "note must be text up to %d characters" % NOTE_MAX)
    return note.strip() or None


# ---------- 6.8 the action log ----------

def log_action(con, kind, what, reason, who, now, shadow=True):
    _guard(con)
    con.executescript(ACTIONS_SCHEMA)
    con.execute("insert into trust_actions(at, kind, what, reason, who, shadow) values(?,?,?,?,?,?)",
                (int(now), kind, what, reason, who, int(bool(shadow))))
    con.execute("delete from trust_actions where at < ?", (int(now) - ACTIONS_KEEP_DAYS * 86400,))


def actions(con, limit=20, kind=None):
    con.executescript(ACTIONS_SCHEMA)
    q, args = "select id, at, kind, what, reason, who, shadow from trust_actions", ()
    if kind:
        q += " where kind = ?"
        args = (kind,)
    keys = ("id", "at", "kind", "what", "reason", "who", "shadow")
    return [dict(zip(keys, r)) for r in con.execute(q + " order by at desc, id desc limit ?", args + (int(limit),))]
