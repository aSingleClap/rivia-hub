# rivia_builder.py (core): Builder B1 — the front door for Rivia's blueprint requests.
#
# Rivia files a blueprint request (goal, pieces marked existing or to_build, proposed hard/soft rules,
# dependencies, reads and changes). Plain code runs Gate 1 (no access beyond what Jordan granted) and
# Gate 2 (reuse check against existing tools, skills, routines and connectors using bge-small with word-overlap
# fallback) immediately and stores the result in ~/rivia/builder.db.
#
# Rules:
#   - She never writes code, never runs Antigravity, never sees the board.
#   - Filing a request builds nothing, switches nothing on, unlocks nothing, and activates no rules.
#   - ~/rivia/builder.db is created ONLY on the first stored request; reads on a missing file create nothing.
#   - ~/rivia/builder.db is NOT private: core/rivia_gcal.py backs it up automatically as a top-level DB.
#   - "mood.change" and "rules.change" can NEVER be granted (hard rules) and are refused outright.
#   - Max 5 new stored requests per New York day.
#   - Jordan's decision route uses door "app_button"; the intake CLI lives in tablet/ops/builder_intake.py.
import json
import math
import os
import re
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timedelta

import rivia_taint as taint
import rivia_time as rtime

DOOR = "app_button"
DB_NAME = "builder"

STATUSES = (
    "checked",
    "needs_jordan",
    "reuse_suggested",
    "approved",
    "imported",
    "declined",
    "done",
)
WAITING_STATUSES = ("checked", "needs_jordan")
OPEN_STATUSES = (*WAITING_STATUSES, "reuse_suggested", "approved")
MARK_STATUSES = ("imported", "declined", "done")

PIECE_TYPES = ("tool", "skill", "routine", "plugin")
PIECE_STATUSES = ("existing", "to_build")
PIECE_KEYS = frozenset({"type", "name", "status", "what"})

PIECE_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{2,40}$")
# Spec 3.6: an EXISTING connector tool may be named <connector>.<tool> (e.g. calendar.list_events). Gate 1 then checks
# it against the live catalog; new pieces keep the plain name rule.
EXISTING_TOOL_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{1,23}\.[a-z][a-z0-9_]{2,40}$")
DEPEND_NAME_RE = re.compile(r"^[a-z][a-z0-9_.-]{1,60}$")
_WORD_RE = re.compile(r"[a-z0-9]+")

GOAL_MIN = 10
GOAL_MAX = 500
PIECES_MIN = 1
PIECES_MAX = 20
WHAT_MIN = 1
WHAT_MAX = 300
RULES_MAX = 10
RULE_MIN = 1
RULE_MAX = 200
DEPENDS_MAX = 10
CAPS_MAX = 15
OTHER_MAX = 120
NOTE_MAX = 300
DAILY_CAP = 5
MY_BLUEPRINTS_MAX = 20
SCREEN_MAX = 50
GOAL_PREVIEW_MAX = 120
ANSWERS_MAX = 800
DAY_LOG_GOAL_MAX = 80

MEANING_THRESHOLD = 0.85
WORD_OVERLAP_THRESHOLD = 0.6
MAX_MATCHES_PER_PIECE = 5

# Fixed capabilities that nothing grants yet.
FIXED_CAPABILITY_DEFS = (
    (
        "location.background",
        "reads",
        "background location access",
        "no existing tool grants background location yet",
        False,
    ),
    (
        "location.live",
        "reads",
        "live location access",
        "no existing tool grants live location yet",
        False,
    ),
    (
        "notifications.read",
        "reads",
        "reading phone notifications",
        "no existing tool grants reading notifications yet",
        False,
    ),
    (
        "texts.read",
        "reads",
        "reading text messages",
        "no existing tool grants reading text messages yet",
        False,
    ),
    (
        "contacts.read",
        "reads",
        "reading contacts",
        "no existing tool grants reading contacts yet",
        False,
    ),
    (
        "sms.send",
        "acts",
        "sending text messages",
        "no existing tool grants sending SMS yet",
        False,
    ),
    (
        "email.send",
        "acts",
        "sending email",
        "no existing tool grants sending email yet",
        False,
    ),
    (
        "calendar.write",
        "acts",
        "writing to Google Calendar",
        "calendar writes are locked until her level-up",
        False,
    ),
    (
        "money.move",
        "acts",
        "moving money or making payments",
        "no existing tool grants moving money yet",
        False,
    ),
    (
        "mood.change",
        "acts",
        "changing Rivia's mood",
        "hard rule: Gemini never gets a tool or code path that changes Rivia's mood",
        True,
    ),
    (
        "rules.change",
        "acts",
        "changing Jordan's rules",
        "hard rule: only Jordan can change rules; Rivia may only suggest them",
        True,
    ),
    (
        "phone.settings",
        "acts",
        "changing phone settings",
        "no existing tool grants changing phone settings yet",
        False,
    ),
)

FIXED_CAPABILITIES = tuple(item[0] for item in FIXED_CAPABILITY_DEFS)
NEVER_GRANTABLE = frozenset(item[0] for item in FIXED_CAPABILITY_DEFS if item[4])
CALENDAR_WRITE_REASON = "calendar writes are locked until her level-up"

_STOPWORDS = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "has", "have",
    "her", "his", "in", "into", "is", "it", "its", "my", "of", "on", "or", "our",
    "she", "that", "the", "their", "them", "this", "to", "with", "you", "your",
})

# Test hooks: tests may replace NOW or EMBED_RUNNER without touching real clocks or llama-embedding.
NOW = time.time
EMBED_RUNNER = None

REQUESTS_SCHEMA = """
create table if not exists requests(
    id integer primary key,
    at real not null,
    body_json text not null,
    status text not null check (status in (
        'checked', 'needs_jordan', 'reuse_suggested', 'approved', 'imported', 'declined', 'done'
    )),
    gate1_json text not null,
    gate2_json text not null,
    decided_at real,
    note text
);
"""
SCHEMA = REQUESTS_SCHEMA + """
create index if not exists requests_at on requests(at desc, id desc);
create index if not exists requests_status on requests(status, id desc);
"""


class BuilderError(Exception):
    def __init__(self, code: str, msg: str, status: int = 400):
        super().__init__(msg)
        self.code = code
        self.status = status


def _now_ts(now=None) -> float:
    if now is None:
        return float(NOW())
    if isinstance(now, bool):
        raise BuilderError("bad_time", "Invalid timestamp.")
    if isinstance(now, (int, float)):
        if not math.isfinite(now):
            raise BuilderError("bad_time", "Invalid timestamp.")
        return float(now)
    if isinstance(now, datetime):
        d = now if now.tzinfo is not None else now.replace(tzinfo=rtime.TZ)
        return float(d.timestamp())
    if isinstance(now, str):
        try:
            return float(rtime.to_epoch(now, name="now"))
        except rtime.RiviaError as e:
            raise BuilderError("bad_time", str(e)) from e
    raise BuilderError("bad_time", "Invalid timestamp.")


def _rivia_root() -> str:
    return os.path.expanduser(os.environ.get("RIVIA_DIR", "~/rivia"))


def db_path() -> str:
    """Path to ~/rivia/builder.db without creating any folder or file."""
    return os.path.join(_rivia_root(), DB_NAME + ".db")


def _open_ro() -> sqlite3.Connection | None:
    """Open builder.db read-only if it exists, else return None without creating any file."""
    path = db_path()
    if not os.path.isfile(path):
        return None
    return sqlite3.connect("file:%s?mode=ro" % path, uri=True, timeout=5)


def _open_rw() -> sqlite3.Connection:
    """Open builder.db for writing (creating it and its schema if needed)."""
    path = db_path()
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    con = sqlite3.connect(path, timeout=10, isolation_level=None)
    try:
        con.executescript(SCHEMA)
        schema_query = "select sql from sqlite_master where type = 'table' and name = 'requests'"
        con.execute("begin immediate")
        if "'approved'" not in con.execute(schema_query).fetchone()[0]:
            con.execute("alter table requests rename to requests_old")
            con.execute(REQUESTS_SCHEMA)
            con.execute("insert into requests select * from requests_old")
            con.execute("drop table requests_old")
            con.execute("create index requests_at on requests(at desc, id desc)")
            con.execute("create index requests_status on requests(status, id desc)")
        columns = {column[1] for column in con.execute("pragma table_info(requests)")}
        if "version" not in columns:
            con.execute("alter table requests add column version integer not null default 1")
        if "plugin" not in columns:
            con.execute("alter table requests add column plugin text")
        con.commit()
    except Exception:
        con.close()
        raise
    return con


def _ny_day_bounds(ts: float) -> tuple[float, float]:
    """[start, end) epoch timestamps for the America/New_York calendar day containing ts (DST-safe)."""
    dt = datetime.fromtimestamp(ts, tz=rtime.TZ)
    start = datetime(dt.year, dt.month, dt.day, 0, 0, 0, tzinfo=rtime.TZ)
    next_day = dt.date() + timedelta(days=1)
    end = datetime(next_day.year, next_day.month, next_day.day, 0, 0, 0, tzinfo=rtime.TZ)
    return float(start.timestamp()), float(end.timestamp())


# ---------- Live discovery (tools, skills, connectors, routines) ----------

def _switch_is_on(switch_id: str | None) -> bool:
    if switch_id is None:
        return True
    try:
        import rivia_toggles as toggles
        if switch_id not in toggles.BY_ID:
            return False
        return bool(toggles.runs(switch_id))
    except Exception:  # noqa: BLE001
        return False


def _live_connectors() -> list[dict]:
    """Loaded ok=True connectors from rivia_connectors (or manifests on disk if load_all() has not run yet)."""
    import rivia_connectors as connectors

    loaded_connectors = list(getattr(connectors, "_CONNECTORS", ()) or ())
    if loaded_connectors:
        return [dict(rec) for rec in loaded_connectors if isinstance(rec, dict) and rec.get("ok")]

    if not connectors.connectors_enabled():
        return []

    out: list[dict] = []
    root = connectors.connectors_dir()
    if not os.path.isdir(root):
        return out
    try:
        entries = sorted(os.listdir(root))
    except OSError:
        return out
    for entry in entries:
        if entry.startswith(".") or entry == "__pycache__" or not connectors.CONNECTOR_NAME_RE.match(entry):
            continue
        folder = os.path.join(root, entry)
        mpath = os.path.join(folder, "manifest.json")
        if not os.path.isdir(folder) or os.path.islink(folder) or not os.path.isfile(mpath) or os.path.islink(mpath):
            continue
        try:
            with open(mpath, encoding="utf-8") as fh:
                raw = json.load(fh)
            manifest = connectors.validate_manifest(raw, folder, folder_name=entry)
        except Exception:  # noqa: BLE001
            continue
        out.append({
            "name": manifest["name"],
            "label": manifest["label"],
            "version": manifest["version"],
            "description": manifest["description"],
            "ok": True,
            "tools": [t["name"] for t in manifest["tools"]],
            "tool_defs": list(manifest["tools"]),
            "google_scopes": list(manifest["google_scopes"]),
            "remember_default": manifest["remember_default"],
            "depends": list(manifest.get("depends") or ()),
        })
    return out


def _live_skills() -> list[dict]:
    """Valid skills currently loaded in the skillbook (on or off)."""
    try:
        import rivia_skillbook as skillbook
        sk = getattr(skillbook, "_SKILLS", None)
        if isinstance(sk, dict):
            return [dict(sk[name]) for name in sorted(sk)]
    except Exception:  # noqa: BLE001
        pass
    return []


def _live_bundles() -> list[dict]:
    """Plugin bundles that loaded (on or off): [{name, label, about}] (a plugin bundle's own format). Never raises."""
    try:
        import rivia_plugins as bundles  # plugin bundles, never connectors
        return [dict(b) for b in bundles.bundle_list()]
    except Exception:  # noqa: BLE001
        return []


def _live_routines() -> list[dict]:
    """Valid routines currently loaded in rivia_routines (on or off): [{name, label, summary}]."""
    try:
        import rivia_routines as routines
        loaded = routines.loaded_routines()
        if isinstance(loaded, list):
            return [
                {
                    "name": str(r["name"]),
                    "label": str(r.get("label") or r["name"]),
                    "summary": str(r.get("summary") or ""),
                }
                for r in loaded
                if isinstance(r, dict) and isinstance(r.get("name"), str)
            ]
    except Exception:  # noqa: BLE001
        pass
    return []


def _live_tool_records() -> list[dict]:
    """Every existing tool from the registry and live connectors, with connector, kind, description, summary, scopes."""
    import rivia_connectors as connectors
    import rivia_registry as registry

    connector_by_name = {rec["name"]: rec for rec in _live_connectors()}
    tool_meta: dict[str, dict] = {}
    for cname, rec in connector_by_name.items():
        for t in rec.get("tool_defs") or ():
            tname = t.get("name")
            if isinstance(tname, str) and tname:
                tool_meta[tname] = {
                    "connector": cname,
                    "label": rec.get("label") or cname,
                    "kind": t.get("kind") if t.get("kind") in ("reads", "acts") else "reads",
                    "description": str(t.get("description") or "").strip(),
                    "summary": str(t.get("summary") or "").strip(),
                    "needs_scopes": list(t.get("needs_scopes") or ()),
                }

    out: list[dict] = []
    seen: set[str] = set()

    for entry in registry.all_entries():
        src = entry.source or ""
        if src.startswith("connector:"):
            cname = src[len("connector:"):]
            meta = tool_meta.get(entry.name) or {}
            runner = getattr(connectors, "_TOOL_RUNNERS", {}).get(entry.name) or {}
            scopes = list(meta.get("needs_scopes") or runner.get("needs_scopes") or ())
            out.append({
                "connector": cname,
                "builtin": False,
                "label": meta.get("label") or entry.label or cname,
                "name": entry.name,
                "kind": entry.kind,
                "description": str(entry.description or meta.get("description") or "").strip(),
                "summary": str(entry.summary or meta.get("summary") or "").strip(),
                "switch": entry.switch or ("connector.%s" % cname),
                "gate": entry.gate,
                "needs_scopes": scopes,
                "is_builtin": False,
            })
        else:
            out.append({
                "connector": None,
                "builtin": True,
                "label": entry.label or "Rivia",
                "name": entry.name,
                "kind": entry.kind,
                "description": str(entry.description or "").strip(),
                "summary": str(entry.summary or "").strip(),
                "switch": entry.switch,
                "gate": entry.gate,
                "needs_scopes": [],
                "is_builtin": True,
            })
        seen.add(entry.name)

    # Also include tools from manifests on disk if load_all() has not populated the registry yet.
    for cname in sorted(connector_by_name):
        rec = connector_by_name[cname]
        for t in rec.get("tool_defs") or ():
            tname = t.get("name")
            if not isinstance(tname, str) or not tname or tname in seen:
                continue
            out.append({
                "connector": cname,
                "builtin": False,
                "label": rec.get("label") or cname,
                "name": tname,
                "kind": t.get("kind") if t.get("kind") in ("reads", "acts") else "reads",
                "description": str(t.get("description") or "").strip(),
                "summary": str(t.get("summary") or "").strip(),
                "switch": "connector.%s" % cname,
                "gate": None,
                "needs_scopes": list(t.get("needs_scopes") or ()),
                "is_builtin": False,
            })
            seen.add(tname)

    return out


# ---------- 1. Capability catalog (rebuilt on every request from live state) ----------

def build_catalog() -> dict[str, dict]:
    """Build the live capability catalog keyed by capability id ('<connector|rivia>.<tool>' + FIXED_CAPABILITIES).

    GRANTED now means all five conditions hold:
      - the tool exists;
      - its connector switch is ON (built-ins always);
      - its connector's dependencies are met;
      - for kind 'acts', the tool is unlocked;
      - its Google scopes are granted.
    """
    import rivia_connectors as connectors
    import rivia_google as google

    try:
        granted_scopes = set(google.granted_scopes())
    except Exception:  # noqa: BLE001
        granted_scopes = set()

    catalog: dict[str, dict] = {}

    for tool in _live_tool_records():
        is_builtin = bool(tool["is_builtin"])
        connector = tool["connector"]
        owner_prefix = "rivia" if is_builtin else connector
        tname = tool["name"]
        kind = tool["kind"]
        cap_id = "%s.%s" % (owner_prefix, tname)

        failed: list[str] = []
        reasons: list[str] = []

        # Condition 1: tool exists (True for every live tool record).
        # Condition 2: connector switch is ON (built-ins always, unless they declare a switch).
        if is_builtin:
            if tool["switch"] is not None and not _switch_is_on(tool["switch"]):
                failed.append("switch_off")
                reasons.append("switch %s is off" % tool["switch"])
        else:
            sw = "connector.%s" % connector
            if not _switch_is_on(sw):
                failed.append("connector_switch_off")
                reasons.append("connector switch %s is off" % sw)
            dep_ok, dep_missing = connectors.depends_status(connector)
            if not dep_ok:
                failed.append("unmet_depends")
                what = ", ".join(dep_missing) if dep_missing else "its dependencies"
                reasons.append("%s needs %s" % (connector, what))

        # Condition 3: for kind 'acts', the tool is unlocked.
        if kind == "acts":
            if is_builtin:
                gate = tool.get("gate")
                if gate is not None:
                    try:
                        unlocked = bool(gate())
                    except Exception:  # noqa: BLE001
                        unlocked = False
                    if not unlocked:
                        failed.append("locked")
                        reasons.append("acting tool %s is locked" % tname)
            else:
                if not connectors.is_tool_unlocked(connector, tname):
                    failed.append("locked")
                    if connector == "calendar":
                        reasons.append("acting tool %s is locked until her level-up" % tname)
                    else:
                        reasons.append("acting tool %s is locked" % tname)

        # Condition 4: its Google scopes are granted.
        needed_scopes = list(tool.get("needs_scopes") or ())
        missing = [s for s in needed_scopes if s not in granted_scopes]
        if missing:
            failed.append("missing_scopes")
            reasons.append("missing Google scope(s): %s" % ", ".join(missing))

        plain_desc = tool["summary"] or tname.replace("_", " ")
        plain = plain_desc if is_builtin else ("%s: %s" % (tool["label"], plain_desc))

        catalog[cap_id] = {
            "id": cap_id,
            "connector": None if is_builtin else connector,
            "builtin": is_builtin,
            "tool": tname,
            "kind": kind,
            "exists": True,
            "granted": len(failed) == 0,
            "never_grantable": False,
            "failed": failed,
            "reasons": reasons,
            "reason": "; ".join(reasons),
            "plain": plain,
            "scopes": needed_scopes,
            "missing_scopes": missing,
        }

    for cap_id, kind, plain, reason, never_grantable in FIXED_CAPABILITY_DEFS:
        if never_grantable:
            failed = ["never_grantable"]
        elif cap_id == "calendar.write":
            failed = ["locked"]
        else:
            failed = ["not_available"]
        catalog[cap_id] = {
            "id": cap_id,
            "connector": cap_id.split(".", 1)[0],
            "builtin": False,
            "tool": None,
            "kind": kind,
            "exists": False,
            "granted": False,
            "never_grantable": never_grantable,
            "failed": failed,
            "reasons": [reason],
            "reason": reason,
            "plain": plain,
            "scopes": [],
            "missing_scopes": [],
        }

    return catalog


def list_catalog() -> list[dict]:
    """Sorted list of every entry in the live capability catalog."""
    cat = build_catalog()
    return [cat[k] for k in sorted(cat)]


# ---------- 2. Input validation (plain sentences) ----------

def _has_control_chars(s: str) -> bool:
    return any(ord(ch) < 32 and ch not in ("\t", "\n", "\r") for ch in s)


def _validate_rule_list(raw: object, field: str, errors: list[str]) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        errors.append("%s must be a list of up to %d short sentences." % (field, RULES_MAX))
        return []
    if len(raw) > RULES_MAX:
        errors.append("%s can have at most %d items." % (field, RULES_MAX))
        return []
    out: list[str] = []
    for idx, item in enumerate(raw):
        if not isinstance(item, str) or _has_control_chars(item):
            errors.append("%s item #%d must be plain text (1 to %d characters)." % (field, idx + 1, RULE_MAX))
            continue
        clean = item.strip()
        if not (RULE_MIN <= len(clean) <= RULE_MAX):
            errors.append("%s item #%d must be between %d and %d characters." % (field, idx + 1, RULE_MIN, RULE_MAX))
            continue
        out.append(clean)
    return out


def _validate_cap_list(raw: object, field: str, catalog: dict[str, dict], errors: list[str]) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        errors.append("%s must be a list of up to %d capability ids." % (field, CAPS_MAX))
        return []
    if len(raw) > CAPS_MAX:
        errors.append("%s can have at most %d items." % (field, CAPS_MAX))
        return []
    out: list[str] = []
    for idx, item in enumerate(raw):
        if not isinstance(item, str) or not item.strip():
            errors.append("%s item #%d must be a capability id or 'other:<short text>'." % (field, idx + 1))
            continue
        clean = item.strip()
        if "\n" in clean or "\r" in clean or _has_control_chars(clean):
            errors.append("%s item #%d must be a single line without control characters." % (field, idx + 1))
            continue
        if clean in catalog:
            if clean not in out:
                out.append(clean)
        elif clean.startswith("other:"):
            short = clean[len("other:"):].strip()
            if not (1 <= len(short) <= OTHER_MAX):
                errors.append(
                    "%s item #%d must have 1 to %d characters after 'other:'." % (field, idx + 1, OTHER_MAX)
                )
                continue
            norm = "other:%s" % short
            if norm not in out:
                out.append(norm)
        else:
            errors.append(
                "%s item #%d (%r) is not in the capability catalog; use a catalog id or 'other:<short text>'."
                % (field, idx + 1, clean)
            )
    return out


def ask_first(his_answers: object) -> dict | None:
    """Her front door: a plan needs what HE wants in it (Jordan, Dec 25: "I said I wanted to build a plug in and she didn't ask me any details on
    it"). Without his answers nothing is filed and she is told to ask. None: go on."""
    if his_answers is not None and (not isinstance(his_answers, str) or his_answers.strip()):
        return None   # a wrong type gets its plain sentence from validate_request
    return {
        "ok": False,
        "code": "ask_first",
        "error": "Not filed: you haven't asked him about it yet.",
        "say": ("Nothing is filed yet. Ask him first, in one short message: the two or three things you can't know, like what exactly it should "
                "do for him, when or how he'd use it, and what it may change. When he has answered, file it with his answers in his_answers. "
                "If he says you should decide, put that there and tell him what you assumed."),
    }


def validate_request(
    goal: object,
    pieces: object,
    hard_rules: object = None,
    soft_rules: object = None,
    depends: object = None,
    reads: object = None,
    changes: object = None,
    *,
    his_answers: object = None,
    catalog: dict[str, dict] | None = None,
) -> tuple[dict | None, list[str]]:
    """Validate and normalize a blueprint request. Returns (normalized_body, []) or (None, [plain_sentences])."""
    cat = build_catalog() if catalog is None else catalog
    errors: list[str] = []

    clean_goal = ""
    if not isinstance(goal, str) or _has_control_chars(goal):
        errors.append("Goal must be plain text between %d and %d characters." % (GOAL_MIN, GOAL_MAX))
    else:
        clean_goal = goal.strip()
        if not (GOAL_MIN <= len(clean_goal) <= GOAL_MAX):
            errors.append("Goal must be between %d and %d characters." % (GOAL_MIN, GOAL_MAX))

    clean_answers = ""
    if his_answers is not None:
        clean_answers = " ".join(his_answers.split()) if isinstance(his_answers, str) and not _has_control_chars(his_answers) else None
        if clean_answers is None or len(clean_answers) > ANSWERS_MAX:
            errors.append("his_answers must be plain text of at most %d characters." % ANSWERS_MAX)

    norm_pieces: list[dict] = []
    if not isinstance(pieces, list) or not (PIECES_MIN <= len(pieces) <= PIECES_MAX):
        errors.append("Pieces must be a list of %d to %d items." % (PIECES_MIN, PIECES_MAX))
    else:
        seen_pieces: set[tuple[str, str]] = set()
        for idx, p in enumerate(pieces):
            if not isinstance(p, dict):
                errors.append("Piece #%d must be an object with type, name, status and what." % (idx + 1))
                continue
            keys = set(p.keys())
            missing = sorted(PIECE_KEYS - keys)
            extra = sorted(keys - PIECE_KEYS)
            if missing:
                errors.append("Piece #%d is missing required field(s): %s." % (idx + 1, ", ".join(missing)))
            if extra:
                errors.append("Piece #%d has unexpected field(s): %s." % (idx + 1, ", ".join(extra)))
            if missing or extra:
                continue

            ptype = p["type"]
            if not isinstance(ptype, str) or ptype not in PIECE_TYPES:
                errors.append("Piece #%d type must be one of: tool, skill, routine, plugin." % (idx + 1))
                continue

            pname = p["name"]
            dotted_ok = (ptype == "tool" and p.get("status") == "existing" and isinstance(pname, str)
                         and EXISTING_TOOL_NAME_RE.match(pname))
            if not isinstance(pname, str) or not (PIECE_NAME_RE.match(pname) or dotted_ok):
                errors.append(
                    "Piece #%d name must start with a lowercase letter and be 3 to 41 lowercase letters, digits or underscores."
                    % (idx + 1)
                )
                continue

            pstatus = p["status"]
            if not isinstance(pstatus, str) or pstatus not in PIECE_STATUSES:
                errors.append("Piece #%d status must be 'existing' or 'to_build'." % (idx + 1))
                continue

            pwhat = p["what"]
            if not isinstance(pwhat, str) or _has_control_chars(pwhat):
                errors.append("Piece #%d what must be plain text (1 to %d characters)." % (idx + 1, WHAT_MAX))
                continue
            clean_what = pwhat.strip()
            if not (WHAT_MIN <= len(clean_what) <= WHAT_MAX):
                errors.append("Piece #%d what must be between %d and %d characters." % (idx + 1, WHAT_MIN, WHAT_MAX))
                continue

            pkey = (ptype, pname)
            if pkey in seen_pieces:
                errors.append("Piece #%d duplicates %s '%s'." % (idx + 1, ptype, pname))
                continue
            seen_pieces.add(pkey)
            norm_pieces.append({
                "type": ptype,
                "name": pname,
                "status": pstatus,
                "what": clean_what,
            })

    norm_hard = _validate_rule_list(hard_rules, "hard_rules", errors)
    norm_soft = _validate_rule_list(soft_rules, "soft_rules", errors)

    norm_depends: list[str] = []
    if depends is not None:
        if not isinstance(depends, list):
            errors.append("depends must be a list of up to %d names." % DEPENDS_MAX)
        elif len(depends) > DEPENDS_MAX:
            errors.append("depends can have at most %d names." % DEPENDS_MAX)
        else:
            for idx, dep in enumerate(depends):
                if (
                    not isinstance(dep, str)
                    or not DEPEND_NAME_RE.match(dep)
                    or dep.endswith((".", "-"))
                    or ".." in dep
                ):
                    errors.append(
                        "depends item #%d must be a lowercase name (2 to 61 letters, digits, _, . or -)."
                        % (idx + 1)
                    )
                    continue
                if dep not in norm_depends:
                    norm_depends.append(dep)

    norm_reads = _validate_cap_list(reads, "reads", cat, errors)
    norm_changes = _validate_cap_list(changes, "changes", cat, errors)

    if errors:
        return None, errors

    return {
        "goal": clean_goal,
        "pieces": norm_pieces,
        "hard_rules": norm_hard,
        "soft_rules": norm_soft,
        "depends": norm_depends,
        "reads": norm_reads,
        "changes": norm_changes,
        **({"his_answers": clean_answers} if clean_answers else {}),
    }, []


# ---------- 3. Gate 1 (plain code: access + existing pieces) ----------

def _existing_names_by_type() -> dict[str, set[str]]:
    tools_set = {t["name"] for t in _live_tool_records()}
    # Spec 3.6: an existing connector tool is also referenced in the dotted form '<connector>.<tool>'
    # (e.g. 'calendar.list_events' for calendar_list_events, or 'calendar.calendar_list_events').
    for t in _live_tool_records():
        cname = t.get("connector")
        if cname:
            tools_set.add("%s.%s" % (cname, t["name"]))
            if t["name"].startswith(cname + "_"):
                tools_set.add("%s.%s" % (cname, t["name"][len(cname) + 1:]))
    skills_set = {s["name"] for s in _live_skills()}
    # A blueprint piece of type 'plugin' is a BUNDLE (not a connector): the plugin bundles that loaded (T170).
    bundles_set = {b["name"] for b in _live_bundles()}
    routines_set = {r["name"] for r in _live_routines()}
    return {
        "tool": tools_set,
        "skill": skills_set,
        "plugin": bundles_set,
        "routine": routines_set,
    }


def run_gate1(
    body: dict,
    *,
    catalog: dict[str, dict] | None = None,
    request_id: int | None = None,
) -> dict:
    """Gate 1 (plain code): every reads/changes capability must be granted now; never-grantable ids are
    refused outright; 'other:' and ungranted ids need Jordan; pieces marked 'existing' must actually exist."""
    cat = build_catalog() if catalog is None else catalog
    req_label = ("Rivia's request #%d" % request_id) if request_id is not None else "Rivia's request"

    refused = False
    refusal_problems: list[str] = []
    problems: list[str] = []
    questions: list[str] = []
    seen_caps: set[str] = set()

    for where in ("reads", "changes"):
        for cap_id in body.get(where) or ():
            if cap_id in seen_caps:
                continue
            seen_caps.add(cap_id)

            if isinstance(cap_id, str) and cap_id.startswith("other:"):
                short = cap_id[len("other:"):].strip()
                problems.append('other: "%s" is not in the capability catalog' % short)
                questions.append('%s needs "%s" (not in the capability catalog). Grant it?' % (req_label, short))
                continue

            entry = cat.get(cap_id)
            if entry is None:
                problems.append("%s: unknown capability" % cap_id)
                questions.append("%s needs %s (unknown capability). Grant it?" % (req_label, cap_id))
                continue

            if entry["never_grantable"]:
                refused = True
                refusal_problems.append("%s: %s" % (cap_id, entry["reason"]))
                continue

            if cap_id == "calendar.write":
                problems.append("calendar.write: %s" % CALENDAR_WRITE_REASON)
                questions.append(
                    "%s needs calendar.write (%s). Grant it?" % (req_label, CALENDAR_WRITE_REASON)
                )
                continue

            if not entry["granted"]:
                problems.append("%s: %s" % (cap_id, entry["reason"]))
                questions.append("%s needs %s (%s). Grant it?" % (req_label, cap_id, entry["plain"]))

    existing_map = _existing_names_by_type()
    for piece in body.get("pieces") or ():
        if piece.get("status") != "existing":
            continue
        ptype = piece.get("type")
        pname = piece.get("name")
        if pname not in existing_map.get(ptype, set()):
            if ptype == "plugin":
                refused = True
                refusal_problems.append(
                    "existing plugin bundle '%s': no plugin bundle by that name exists; "
                    "a bundle only groups existing reading tools, skills and routines (it owns a skill or routine "
                    "only if it says so), so reference an existing connector as tool pieces" % pname
                )
            else:
                problems.append("existing %s '%s': does not exist" % (ptype, pname))

    if refused:
        all_problems = refusal_problems + problems
        return {
            "ok": False,
            "refused": True,
            "needs_jordan": False,
            "problems": all_problems,
            "questions": [],
        }

    has_problems = len(problems) > 0
    return {
        "ok": not has_problems,
        "refused": False,
        "needs_jordan": has_problems,
        "problems": problems,
        "questions": questions,
    }


# What he reads about something the plan needs and that isn't there or isn't allowed yet.
_MISSING_WORDS = {"connector_switch_off": "switched off under Connectors", "switch_off": "switched off", "locked": "locked under Connectors",
                  "missing_scopes": "needs Google's permission", "unmet_depends": "needs another connector first"}
TAP_AGAIN = "tap Approve again if it should be built anyway (that switches nothing on)"
TAP_AGAIN_WITHIN_S = 15 * 60
_SHOWN: dict[int, tuple[str, float]] = {}   # version and time of the plan whose open points he saw


def open_points(body: dict, *, catalog: dict[str, dict] | None = None) -> list[str]:
    """What the plan needs and doesn't have right now, in plain words, each once. Asked anew every time: he may have switched it on meanwhile."""
    cat = build_catalog() if catalog is None else catalog
    out: list[str] = []
    for cap_id in list(body.get("reads") or ()) + list(body.get("changes") or ()):
        cap_id = str(cap_id)
        entry = cat.get(cap_id)
        if cap_id.startswith("other:"):
            out.append("%s (doesn't exist yet)" % cap_id[len("other:"):].strip())
        elif entry is None:
            out.append("%s (doesn't exist)" % cap_id)
        elif not entry["granted"] or cap_id == "calendar.write":
            out.append("%s (%s)" % (entry["plain"], _MISSING_WORDS.get((entry.get("failed") or [""])[0], "not possible yet")))
    names = _existing_names_by_type()
    for piece in body.get("pieces") or ():
        if piece.get("status") == "existing" and piece.get("name") not in names.get(piece.get("type"), set()):
            out.append("the %s %s (doesn't exist)" % (piece.get("type"), piece.get("name")))
    return list(dict.fromkeys(out))


# ---------- 4. Gate 2 (plain code + bge-small reuse check) ----------

def _embed_texts(texts: list[str], runner=None) -> list[list[float]] | None:
    if not texts:
        return []
    import rivia_embed as embed

    eff_runner = runner if runner is not None else EMBED_RUNNER
    if eff_runner is None:
        if getattr(embed.embed, "__module__", "") == "rivia_embed":
            if not (os.path.isfile(embed.MODEL_PATH) and os.access(embed.BIN, os.X_OK)):
                return None
    try:
        vecs = embed.embed(texts, runner=eff_runner)
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(vecs, list) or len(vecs) != len(texts):
        return None
    for v in vecs:
        if not isinstance(v, (list, tuple)) or not v:
            return None
    return vecs


def _cosine(a, b) -> float:
    if len(a) != len(b) or not a:
        return 0.0
    dot = 0.0
    na = 0.0
    nb = 0.0
    for x, y in zip(a, b):
        fx = float(x)
        fy = float(y)
        dot += fx * fy
        na += fx * fx
        nb += fy * fy
    if na <= 0.0 or nb <= 0.0:
        return 0.0
    val = dot / (math.sqrt(na) * math.sqrt(nb))
    if not math.isfinite(val):
        return 0.0
    return val


def _norm_word(w: str) -> str:
    if len(w) > 3 and w.endswith("s") and not w.endswith(("ss", "us", "is")):
        return w[:-1]
    return w


def _content_words(text: str) -> set[str]:
    raw = [_norm_word(w) for w in _WORD_RE.findall((text or "").lower().replace("_", " "))]
    filtered = {w for w in raw if len(w) >= 2 and w not in _STOPWORDS}
    return filtered if filtered else set(raw)


def _word_overlap(what_text: str, target_text: str) -> float:
    """Fraction of content words in 'what_text' that appear in 'target_text'."""
    pw = _content_words(what_text)
    if not pw:
        return 0.0
    tw = _content_words(target_text)
    if not tw:
        return 0.0
    shared = len(pw & tw)
    if len(pw) >= 2 and shared < 2:
        return 0.0
    return shared / float(len(pw))


def _reuse_targets() -> list[dict]:
    """Reusable tools, skills, routines, plugin bundles and connectors with text for similarity scoring."""
    targets: list[dict] = []
    for tool in _live_tool_records():
        if tool["is_builtin"] and tool["label"] == "Self":
            continue
        name = tool["name"]
        desc = tool["description"] or tool["summary"] or ""
        targets.append({
            "kind": "tool",
            "name": name,
            "text": "%s: %s" % (name, desc) if desc else name,
        })
    for sk in _live_skills():
        name = sk["name"]
        summary = sk.get("summary") or ""
        targets.append({
            "kind": "skill",
            "name": name,
            "text": "%s: %s" % (name, summary) if summary else name,
        })
    for rt in _live_routines():
        name = rt["name"]
        summary = rt.get("summary") or ""
        targets.append({
            "kind": "routine",
            "name": name,
            "text": "%s: %s" % (name, summary) if summary else name,
        })
    for bundle in _live_bundles():
        name = bundle["name"]
        about = bundle.get("about") or ""
        targets.append({
            "kind": "plugin",  # a plugin piece is a bundle
            "name": name,
            "text": "%s: %s" % (name, about) if about else name,
        })
    for conn in _live_connectors():
        name = conn["name"]
        desc = conn.get("description") or ""
        targets.append({
            "kind": "connector",
            "name": name,
            "text": "%s: %s" % (name, desc) if desc else name,
        })
    return targets


def _name_match_score(piece_name: str, target_name: str) -> tuple[float, str] | None:
    """Check exact or prefix name match. Returns (score, 'exact'|'prefix') or None."""
    a = piece_name.lower()
    b = target_name.lower()
    if a == b:
        return 1.0, "exact"
    if a.startswith(b) or b.startswith(a):
        ratio = min(len(a), len(b)) / float(max(len(a), len(b)))
        score = round(0.9 + 0.09 * ratio, 3)
        return score, "prefix"
    return None


def run_gate2(body: dict, *, runner=None) -> list[dict]:
    """Gate 2 (plain code + bge-small): compare each 'to_build' piece with existing tools, skills, routines and connectors.

    Returns [{piece, matches: [{kind, name, score}], advice: 'use <x>' | 'extend <x>' | 'new'}].
    """
    to_build = [p for p in (body.get("pieces") or ()) if p.get("status") == "to_build"]
    if not to_build:
        return []

    targets = _reuse_targets()

    # Batch-embed all to_build pieces and existing targets in one call (falls back to word overlap if unavailable).
    piece_embed_texts = ["%s: %s" % (p["name"], p["what"]) for p in to_build]
    target_embed_texts = [t["text"] for t in targets]
    vecs = _embed_texts(piece_embed_texts + target_embed_texts, runner=runner) if targets else None
    if vecs is not None:
        piece_vecs = vecs[:len(to_build)]
        target_vecs = vecs[len(to_build):]
    else:
        piece_vecs = None
        target_vecs = None

    results: list[dict] = []
    for pidx, piece in enumerate(to_build):
        pname = piece["name"]
        ptype = piece["type"]
        pwhat = piece["what"]
        # Each piece needs a replacement of its own kind: a tool by a tool, a skill by a skill, a routine by a
        # routine, a plugin (bundle) only by an existing bundle. Connectors are outside services, never a
        # replacement for a bundle (Jordan's decisions 30 and 46).
        target_kind = ptype

        best_by_key: dict[tuple[str, str], dict] = {}

        def _record(kind: str, name: str, score: float, how: str) -> None:
            key = (kind, name)
            rscore = round(float(score), 3)
            cur = best_by_key.get(key)
            if cur is None or rscore > cur["score"] or (rscore == cur["score"] and how == "exact"):
                best_by_key[key] = {
                    "kind": kind,
                    "name": name,
                    "score": rscore,
                    "how": how,
                }

        for tidx, target in enumerate(targets):
            tkind = target["kind"]
            if tkind != target_kind:
                continue
            tname = target["name"]

            # 1. Exact or prefix name match -> duplicate.
            nm = _name_match_score(pname, tname)
            if nm is not None:
                _record(tkind, tname, nm[0], nm[1])

            # 2. Meaning similarity (>= 0.85) or word-overlap fallback (>= 0.6) -> possible duplicate.
            if piece_vecs is not None and target_vecs is not None:
                sim = _cosine(piece_vecs[pidx], target_vecs[tidx])
                if sim >= MEANING_THRESHOLD:
                    _record(tkind, tname, sim, "meaning")
            else:
                ov = _word_overlap(pwhat, target["text"])
                if ov >= WORD_OVERLAP_THRESHOLD:
                    _record(tkind, tname, ov, "word_overlap")

        ranked = sorted(
            best_by_key.values(),
            key=lambda m: (-m["score"], m["name"]),
        )[:MAX_MATCHES_PER_PIECE]
        if not ranked:
            advice = "new"
        else:
            top = ranked[0]
            if top["how"] == "exact" or (top["how"] == "meaning" and top["score"] >= 0.92):
                advice = "use %s" % top["name"]
            else:
                advice = "extend %s" % top["name"]

        results.append({
            "piece": pname,
            "matches": [{"kind": m["kind"], "name": m["name"], "score": m["score"]} for m in ranked],
            "advice": advice,
        })

    return results


def _gate2_has_duplicates(gate2: list[dict]) -> bool:
    return any(isinstance(item, dict) and item.get("advice") != "new" for item in (gate2 or ()))


# ---------- 5. Storage, submission, views and intake helpers ----------

def _next_step(status: str, gate1: dict | None = None, gate2: list | None = None, *, note: str | None = None) -> str:
    if status == "checked":
        return "Both checks passed. It waits for his yes in the app, under Activity, Approvals."
    if status == "needs_jordan":
        return ("It waits for his yes in the app, under Activity, Approvals. It needs something that isn't there or isn't switched on yet: "
                "his first tap on Approve shows him what, a second one says yes to it.")
    if status == "reuse_suggested":
        advices = [item.get("advice") for item in (gate2 or ()) if isinstance(item, dict) and item.get("advice") != "new"]
        if advices:
            return "Reuse suggested (%s). Review existing pieces before building new ones." % ", ".join(advices[:3])
        return "Reuse suggested by Gate 2."
    if status == "imported":
        return "Claude Code is building it. The app's Activity screen shows it."
    if status == "approved":
        return ("Jordan approved it. It's no longer under Activity, Approvals: the app's Activity screen shows it, under Running, until it's built. "
                "Claude Code builds it when Jordan next has it work on you, so it isn't there at once.")
    if status == "declined":
        return ("Declined by Jordan: %s" % note) if note else "Declined by Jordan."
    if status == "done":
        return "Completed."
    return "Pending review."


def _row_to_full(row: tuple) -> dict:
    rid, at, body_json, status, gate1_json, gate2_json, decided_at, note = row[:8]
    version, plugin = row[8:] if len(row) > 8 else (1, None)
    try:
        body = json.loads(body_json) if body_json else {}
    except ValueError:
        body = {}
    try:
        g1 = json.loads(gate1_json) if gate1_json else {}
    except ValueError:
        g1 = {}
    try:
        g2 = json.loads(gate2_json) if gate2_json else []
    except ValueError:
        g2 = []
    return {
        "id": int(rid),
        "version": str(version),
        "plugin": plugin,
        "editable": status in OPEN_STATUSES and plugin is None,
        "at": at,
        "goal": str(body.get("goal") or ""),
        "pieces": list(body.get("pieces") or ()),
        "hard_rules": list(body.get("hard_rules") or ()),
        "soft_rules": list(body.get("soft_rules") or ()),
        "his_answers": str(body.get("his_answers") or ""),
        "depends": list(body.get("depends") or ()),
        "reads": list(body.get("reads") or ()),
        "changes": list(body.get("changes") or ()),
        "after_outside_text": body.get("after_outside_text", False),
        "outside_text_source": body.get("outside_text_source"),
        "status": status,
        "gate1": g1,
        "gate2": g2,
        "next": _next_step(status, g1, g2, note=note),
        "decided_at": decided_at,
        "note": note,
    }


def _write_day_log(goal: str, req_id: int, status: str, ts: float) -> int:
    """Write the usual tool row to today.db when Layer 9 is on (never raises; never creates today.db when off)."""
    try:
        import rivia_memory as memory
        note = "filed a builder request: %s" % goal[:DAY_LOG_GOAL_MAX]
        return memory.log_tool(
            connector="rivia",
            tool="request_blueprint",
            text=note,
            meta={"request_id": req_id, "status": status},
            now=ts,
        )
    except Exception:  # noqa: BLE001
        return 0


def submit_request(
    goal: object,
    pieces: object,
    hard_rules: object = None,
    soft_rules: object = None,
    depends: object = None,
    reads: object = None,
    changes: object = None,
    *,
    his_answers: object = None,
    now=None,
    runner=None,
) -> dict:
    """Validate, run Gate 1 and Gate 2, store in ~/rivia/builder.db (max 5 per NY day), and write Day Log row."""
    outside_text = taint.since()
    catalog = build_catalog()
    body, errors = validate_request(
        goal,
        pieces,
        hard_rules=hard_rules,
        soft_rules=soft_rules,
        depends=depends,
        reads=reads,
        changes=changes,
        his_answers=his_answers,
        catalog=catalog,
    )
    if errors or body is None:
        return {
            "ok": False,
            "code": "bad_request",
            "error": " ".join(errors),
            "errors": errors,
        }

    # Gate 1 first (never-grantable capabilities are refused outright without writing builder.db).
    g1_pre = run_gate1(body, catalog=catalog)
    if g1_pre["refused"]:
        reason = "; ".join(g1_pre["problems"])
        return {
            "ok": False,
            "code": "refused",
            "status": "refused",
            "error": reason,
            "say": "That blueprint request was refused: %s" % reason,
            "gate1": g1_pre,
        }

    # Gate 2 (reuse check against existing tools, skills, routines and connectors).
    g2 = run_gate2(body, runner=runner)

    if not g1_pre["ok"]:
        status = "needs_jordan"
    elif _gate2_has_duplicates(g2):
        status = "reuse_suggested"
    else:
        status = "checked"

    ts = _now_ts(now)
    day_start, day_end = _ny_day_bounds(ts)

    body_json = json.dumps({
        **body,
        "after_outside_text": outside_text is not None,
        "outside_text_source": outside_text["source"] if outside_text else None,
    }, sort_keys=True, separators=(",", ":"))
    g2_json = json.dumps(g2, sort_keys=True, separators=(",", ":"))

    # Check daily cap before creating builder.db if it already exists, and atomically inside BEGIN IMMEDIATE.
    con = _open_rw()
    try:
        con.execute("begin immediate")
        try:
            today_count = con.execute(
                "select count(*) from requests where at >= ? and at < ? and plugin is null",
                (day_start, day_end),
            ).fetchone()[0]
            if today_count >= DAILY_CAP:
                con.execute("rollback")
                return {
                    "ok": False,
                    "code": "daily_limit",
                    "error": "You have already filed %d blueprint requests today (New York time). Try again tomorrow."
                    % DAILY_CAP,
                }
            cur = con.execute(
                "insert into requests(at, body_json, status, gate1_json, gate2_json, decided_at, note) "
                "values (?, ?, ?, ?, ?, null, null)",
                (ts, body_json, status, json.dumps(g1_pre, sort_keys=True, separators=(",", ":")), g2_json),
            )
            req_id = int(cur.lastrowid)
            g1 = run_gate1(body, catalog=catalog, request_id=req_id)
            con.execute(
                "update requests set gate1_json = ? where id = ?",
                (json.dumps(g1, sort_keys=True, separators=(",", ":")), req_id),
            )
            con.execute("commit")
        except Exception:
            con.execute("rollback")
            raise
    finally:
        con.close()

    _write_day_log(body["goal"], req_id, status, ts)

    return {
        "ok": True,
        "id": req_id,
        "at": ts,
        "status": status,
        "gate1": g1,
        "gate2": g2,
        "next": _next_step(status, g1, g2),
        "say": (
            "Filed as plan #%d, but it isn't under Activity, Approvals: %s Tell him what there is already and ask if that will do." % (req_id, _next_step(status, g1, g2))
            if status == "reuse_suggested" else
            "Filed blueprint request #%d (%s). Jordan and the builder decide what gets built; "
            "nothing is built or turned on by filing." % (req_id, status)
        ),
    }


def my_blueprints(limit: int = MY_BLUEPRINTS_MAX) -> list[dict]:
    """Rivia's own requests with gate results and outside-text markers, newest first, max 20.
    Never creates builder.db."""
    try:
        lim = int(limit)
    except (TypeError, ValueError):
        lim = MY_BLUEPRINTS_MAX
    lim = max(1, min(lim, MY_BLUEPRINTS_MAX))

    con = _open_ro()
    if con is None:
        return []
    try:
        try:
            rows = con.execute(
                "select id, at, body_json, status, gate1_json, gate2_json, decided_at, note "
                "from requests order by at desc, id desc limit ?",
                (lim,),
            ).fetchall()
        except sqlite3.OperationalError:
            return []
        out: list[dict] = []
        for row in rows:
            full = _row_to_full(row)
            out.append({
                "id": full["id"],
                "at": full["at"],
                "goal": full["goal"][:GOAL_PREVIEW_MAX],
                "his_answers": full["his_answers"],
                "status": full["status"],
                "gate1": full["gate1"],
                "gate2": full["gate2"],
                "next": full["next"],
                "after_outside_text": full["after_outside_text"],
                "outside_text_source": full["outside_text_source"],
            })
        return out
    finally:
        con.close()


def list_requests(*, statuses: tuple[str, ...] | None = None, limit: int | None = SCREEN_MAX,
                  approved_first: bool = False) -> list[dict]:
    """Full blueprint requests, newest first by default. None removes the limit."""
    try:
        lim = -1 if limit is None else max(1, min(int(limit), 200))
    except (TypeError, ValueError):
        lim = SCREEN_MAX

    con = _open_ro()
    if con is None:
        return []
    try:
        try:
            order = "(status = 'approved') desc, " if approved_first else ""
            query = _request_query(con)
            params = ()
            if statuses:
                clean_st = [s for s in statuses if s in STATUSES]
                if not clean_st:
                    return []
                placeholders = ",".join("?" for _ in clean_st)
                query += " where status in (%s)" % placeholders
                params = tuple(clean_st)
            rows = con.execute(query + " order by " + order + "at desc, id desc limit ?", params + (lim,)).fetchall()
        except sqlite3.OperationalError:
            return []
        return [_row_to_full(r) for r in rows]
    finally:
        con.close()


def get_request(req_id: int) -> dict | None:
    """Read one blueprint request by id, or None if missing. Never creates builder.db."""
    if isinstance(req_id, bool) or not isinstance(req_id, int) or req_id < 1:
        return None
    con = _open_ro()
    if con is None:
        return None
    try:
        try:
            row = con.execute(
                _request_query(con) + " where id = ?",
                (req_id,),
            ).fetchone()
        except sqlite3.OperationalError:
            return None
        return _row_to_full(row) if row is not None else None
    finally:
        con.close()


def _request_query(con):
    columns = {column[1] for column in con.execute("pragma table_info(requests)")}
    version = "version" if "version" in columns else "1"
    plugin = "plugin" if "plugin" in columns else "null"
    return f"select id, at, body_json, status, gate1_json, gate2_json, decided_at, note, {version}, {plugin} from requests"


def edit_request(req_id, version, fields, *, door, now=None):
    if door != DOOR:
        raise BuilderError("not_allowed", "Use the app button to edit a plan.", status=403)
    rid = _validate_id(req_id)
    plan = get_request(rid)

    def check(current):
        if current is None:
            raise BuilderError("not_found", "No such plan.", status=404)
        if current["status"] in ("imported", "done"):
            raise BuilderError("building", "It's being built already. Tell Rivia what should change.", status=409)
        if not current["editable"]:
            raise BuilderError("not_editable", "Open the plugin to change its plan." if current["plugin"]
                               else "This plan is closed.", status=409)
        if current["version"] != version:
            raise BuilderError("changed", "This changed. Look again.", status=409)

    check(plan)
    body, problems = validate_request(**fields, depends=plan["depends"], reads=plan["reads"], changes=plan["changes"])
    if problems:
        raise BuilderError("bad_value", " ".join(problems))
    gate1 = run_gate1(body, request_id=rid)
    if gate1["refused"]:
        raise BuilderError("refused", " ".join(gate1["problems"]))
    gate2 = run_gate2(body)
    for key in ("after_outside_text", "outside_text_source"):
        body[key] = plan[key]
    if not gate1["ok"]:
        status = "needs_jordan"
    elif _gate2_has_duplicates(gate2):
        status = "reuse_suggested"
    else:
        status = "checked"
    with closing(_open_rw()) as con, con:
        con.execute("begin immediate")
        current = con.execute(_request_query(con) + " where id = ?", (rid,)).fetchone()
        check(_row_to_full(current) if current else None)
        con.execute("update requests set body_json=?, gate1_json=?, gate2_json=?, status=?, "
                    "decided_at=null, note=null, version=version+1 where id=?",
                    (json.dumps(body), json.dumps(gate1), json.dumps(gate2), status, rid))
        edited = _row_to_full(con.execute(_request_query(con) + " where id = ?", (rid,)).fetchone())
    _SHOWN.pop(rid, None)
    return {"ok": True, "request": edited}


def prepare_plugin_plan(name, draft, parts):
    """Prepare the linked blueprint before taking either SQLite write lock."""
    body = {
        "goal": "Build the missing parts for " + draft["label"],
        "pieces": [{"type": "tool", "name": f"part_{part['id']}", "status": "to_build",
                    "what": part["title"] + ". " + part["text"]} for part in parts],
    }
    return name, json.dumps(body), json.dumps(run_gate1(body)), json.dumps(run_gate2(body))


def save_plugin_plan(con, request_id, plan, ts, *, deleting=False):
    """Write through the plugin transaction's attached builder database."""
    current = con.execute("select status from builder.requests where id = ?", (request_id,)).fetchone()
    status = current[0] if current else None
    if status == "imported":
        if deleting:
            return request_id
        raise BuilderError("building", "It's being built already. Tell Rivia what should change.", status=409)
    if not plan:
        if status in OPEN_STATUSES:
            con.execute("update builder.requests set status='declined', decided_at=?, version=version+1 where id=?",
                        (ts, request_id))
        return None
    name, body, gate1, gate2 = plan
    if status in OPEN_STATUSES:
        con.execute("update builder.requests set body_json=?, gate1_json=?, gate2_json=?, "
                    "status='approved', decided_at=?, version=version+1 where id=?",
                    (body, gate1, gate2, ts, request_id))
        return request_id
    return con.execute(
        "insert into builder.requests(at,body_json,status,gate1_json,gate2_json,decided_at,plugin) "
        "values (?,?,'approved',?,?,?,?)", (ts, body, gate1, gate2, ts, name),
    ).lastrowid


def hub_status() -> dict[str, int]:
    """Hub status 'builder' section: counts by status, zero request text. Never creates builder.db."""
    counts = {s: 0 for s in STATUSES}
    con = _open_ro()
    if con is None:
        return counts
    try:
        try:
            rows = con.execute("select status, count(*) from requests group by status").fetchall()
        except sqlite3.OperationalError:
            return counts
        for st, n in rows:
            if st in counts:
                counts[st] = int(n)
        return counts
    finally:
        con.close()


def screen_view(limit: int = SCREEN_MAX) -> dict:
    """Data for GET /phone/v1/screens/blueprints. Never creates builder.db."""
    return {
        "ok": True,
        "requests": list_requests(limit=limit),
        "counts": hub_status(),
    }


def _validate_id(value: object) -> int:
    if type(value) is not int or not 0 < value < 2**63:
        raise BuilderError("bad_request", "id must be a positive integer.")
    return value


def _validate_note(note: object) -> str | None:
    if note is None:
        return None
    if not isinstance(note, str) or _has_control_chars(note):
        raise BuilderError("bad_value", "note must be plain text.")
    clean = note.strip()
    if len(clean) > NOTE_MAX:
        raise BuilderError("bad_value", "note must be at most %d characters." % NOTE_MAX)
    return clean or None


def decide_request(req_id: object, decision: str, *, door: str, note: object = None, now=None) -> dict:
    """Record Jordan's decision. A plan that needs something that isn't there yet takes two taps: the first shows him what, the second, within a
    quarter of an hour, says yes to it. A yes never grants or switches on anything; what is never allowed was refused when she filed it."""
    if door != DOOR:
        raise BuilderError("not_allowed", "Only Jordan's app can decide blueprint requests.", status=403)
    return _decide_request(req_id, decision, note=note, now=now)


def withdraw_request(req_id, *, now=None):
    import rivia_rules
    import rivia_taint

    if rivia_rules.current_origin() != "chat" or rivia_taint.is_tainted(now=now):
        raise BuilderError("not_allowed", "You can only take back a request in chat before reading outside text.", status=403)
    return _decide_request(req_id, "decline", note=None, now=now, withdraw=True)


def _decide_request(req_id, decision, *, note, now, withdraw=False):
    if decision not in ("approve", "decline"):
        raise BuilderError("bad_value", "Decision must be 'approve' or 'decline'.")
    rid = _validate_id(req_id)
    clean_note = _validate_note(note)
    if not os.path.isfile(db_path()):
        raise BuilderError("not_found", "No such plan.", status=404)

    ts = _now_ts(now)
    plan = get_request(rid)
    missing = open_points(plan) if plan and decision == "approve" and plan["status"] == "needs_jordan" else []
    shown_version, shown_at = _SHOWN.get(rid, (None, float("-inf")))
    if missing and (shown_version != plan["version"] or not 0 <= ts - shown_at <= TAP_AGAIN_WITHIN_S):
        _SHOWN[rid] = plan["version"], ts
        return {"id": rid, "decision": decision, "status": plan["status"], "grants_needed": missing + [TAP_AGAIN], "problems": []}
    con = _open_rw()
    try:
        con.execute("begin immediate")
        try:
            row = con.execute("select status, note, version, plugin, decided_at from requests where id = ?", (rid,)).fetchone()
            if row is None:
                raise BuilderError("not_found", "No such plan.", status=404)
            cur_status, cur_note, cur_version, plugin, decided_at = row
            if withdraw and (plugin is not None or cur_version != 1 or decided_at is not None):
                raise BuilderError("cannot_withdraw", "He can decline this request on Activity.", status=409)
            if plan is None or str(cur_version) != plan["version"]:
                raise BuilderError("changed", "This changed. Look again.", status=409)
            if withdraw and cur_status not in (*WAITING_STATUSES, "reuse_suggested"):
                raise BuilderError("cannot_withdraw", "Only your own waiting requests can be taken back.", status=409)
            if missing and clean_note is None:
                clean_note = ("He said yes although it needs: %s" % "; ".join(missing))[:NOTE_MAX]
            if decision == "approve" and cur_status not in ("checked", "needs_jordan"):
                raise BuilderError("cannot_approve", "Blueprint request is %s." % cur_status, status=409)
            if cur_status in ("declined", "done"):
                raise BuilderError("already_decided", "Blueprint request is already %s." % cur_status, status=409)
            status = "approved" if decision == "approve" else "declined"
            final_note = clean_note if clean_note is not None else cur_note
            con.execute(
                "update requests set status = ?, decided_at = ?, note = ?, version=version+1 where id = ?",
                (status, ts, final_note, rid),
            )
            con.execute("commit")
            _SHOWN.pop(rid, None)
        except Exception:
            con.execute("rollback")
            raise
    finally:
        con.close()

    return {
        "id": rid,
        "decision": decision,
        "status": status,
        "decided_at": ts,
        "note": final_note,
    }


def decline_request(req_id: object, *, door: str = DOOR, note: object = None, now=None) -> dict:
    return decide_request(req_id, "decline", door=door, note=note, now=now)


def mark_request(req_id: object, status: object, *, note: object = None, now=None) -> dict:
    """Update a blueprint request's status to imported|declined|done (for tablet/ops/builder_intake.py)."""
    rid = _validate_id(req_id)
    if not isinstance(status, str) or status not in MARK_STATUSES:
        raise BuilderError("bad_value", "status must be one of: imported, declined, done.")
    clean_note = _validate_note(note)
    if not os.path.isfile(db_path()):
        raise BuilderError("not_found", "No such plan.", status=404)

    ts = _now_ts(now)
    con = _open_rw()
    try:
        con.execute("begin immediate")
        try:
            row = con.execute("select status, note from requests where id = ?", (rid,)).fetchone()
            if row is None:
                raise BuilderError("not_found", "No such plan.", status=404)
            _cur_status, cur_note = row
            final_note = clean_note if clean_note is not None else cur_note
            con.execute(
                "update requests set status = ?, decided_at = ?, note = ?, version=version+1 where id = ?",
                (status, ts, final_note, rid),
            )
            con.execute("commit")
        except Exception:
            con.execute("rollback")
            raise
    finally:
        con.close()

    return {
        "ok": True,
        "id": rid,
        "status": status,
        "decided_at": ts,
        "note": final_note,
    }


def format_board_draft(req: dict) -> str:
    """Format one blueprint request as a board-ready instructions draft (for builder_intake.py --export)."""
    at_val = req.get("at")
    try:
        filed_str = datetime.fromtimestamp(float(at_val), tz=rtime.TZ).replace(microsecond=0).isoformat()
    except (TypeError, ValueError, OSError):
        filed_str = str(at_val)

    lines: list[str] = [
        "# Blueprint Request #%s (status: %s, filed: %s)" % (req.get("id"), req.get("status"), filed_str),
        "",
        "## Goal",
        str(req.get("goal") or ""),
        "",
        "## What he wants, in his words",
        str(req.get("his_answers") or "(he wasn't asked)"),
        "",
        "## Pieces",
    ]
    for p in req.get("pieces") or ():
        lines.append("- [%s] %s `%s`: %s" % (p.get("status"), p.get("type"), p.get("name"), p.get("what")))

    lines.extend(["", "## Dependencies"])
    deps = req.get("depends") or []
    if deps:
        for d in deps:
            lines.append("- %s" % d)
    else:
        lines.append("- (none)")

    lines.extend(["", "## Access: Reads & Changes"])
    reads = req.get("reads") or []
    changes = req.get("changes") or []
    lines.append("- Reads: %s" % (", ".join(reads) if reads else "(none)"))
    lines.append("- Changes: %s" % (", ".join(changes) if changes else "(none)"))

    lines.extend(["", "## Proposed Rules (proposals only; NOT active)"])
    hrules = req.get("hard_rules") or []
    srules = req.get("soft_rules") or []
    lines.append("Hard rules:")
    if hrules:
        for r in hrules:
            lines.append("- %s" % r)
    else:
        lines.append("- (none)")
    lines.append("Soft rules:")
    if srules:
        for r in srules:
            lines.append("- %s" % r)
    else:
        lines.append("- (none)")

    g1 = req.get("gate1") or {}
    lines.extend(["", "## Gate 1 (Access & Existing-Piece Check)"])
    lines.append("- Result: %s" % ("PASS" if g1.get("ok") else ("REFUSED" if g1.get("refused") else "NEEDS JORDAN")))
    g1_probs = g1.get("problems") or []
    if g1_probs:
        lines.append("Problems:")
        for prob in g1_probs:
            lines.append("- %s" % prob)
    g1_qs = g1.get("questions") or []
    if g1_qs:
        lines.append("Questions for Jordan:")
        for q in g1_qs:
            lines.append("- %s" % q)

    g2 = req.get("gate2") or []
    lines.extend(["", "## Gate 2 (Reuse Check)"])
    if g2:
        for item in g2:
            matches = item.get("matches") or []
            if matches:
                m_str = ", ".join(
                    "%s %s (score=%s)" % (m.get("kind"), m.get("name"), m.get("score"))
                    for m in matches
                )
                lines.append("- `%s` -> %s (matches: %s)" % (item.get("piece"), item.get("advice"), m_str))
            else:
                lines.append("- `%s` -> %s" % (item.get("piece"), item.get("advice")))
    else:
        lines.append("- (no to_build pieces)")

    if req.get("note"):
        lines.extend(["", "## Note", str(req["note"])])

    lines.extend([
        "",
        "Note: Rivia only filed this blueprint request. Nothing has been built, enabled, or turned into a rule.",
    ])
    return "\n".join(lines) + "\n"
