# rivia_rules.py (core): per-connector rules tables, plain-code hard-rule checker,
# meaning+text rule search, and Rivia's pending rule suggestions (Builder K2).
#
# Each connector (built-ins use folder name "rivia") stores its rules in
# ~/rivia/connectors/<connector>/rules.db, opened via rivia_appkit.open_db(connector, "rules.db").
#
# Rules:
#   - rules.db is created ONLY on the first write; reading a missing file means "no rules".
#   - Every write to `rules` goes through write_rule(), writing a `rules_log` row in the same transaction.
#   - Only Jordan's app (door "app_button") can write rules or accept/decline suggestions.
#   - Rivia can only check, search, and suggest (pending suggestions only, cap 10 per connector).
#   - Hard rules are evaluated by ONE plain-code checker (evaluate), never a model.
#   - check_my_plan and search_rules can never be blocked or targeted by a hard rule.
#   - Meaning search uses bge-small via rivia_embed.embed and falls back to FTS5 when embed returns None.
#   - Nothing here touches Rivia's mood, emotion, skill tree, locks, or taint rules.
import contextlib
import contextvars
import json
import math
import os
import re
import sqlite3
import time
from datetime import datetime

import rivia_connector_compat as compat
from rivia_connector_settings import CONNECTOR_NAME_RE
import rivia_time as rtime

DOOR = "app_button"
TEXT_MIN = 1
TEXT_MAX = 300
WHY_MAX = 300
NOTE_MAX = 300
PENDING_CAP = 10
MAX_SEARCH_RESULTS = 10
MAX_REMINDERS = 5
MAX_LOG_ROWS = 20
MAX_EVAL_STEPS = 50
MAX_ARG_LIST = 50
MAX_ARG_VAL_LEN = 200
MAX_DAILY_N = 1000

KINDS = ("hard", "soft")
SOURCES = ("jordan", "suggestion")
ACTIONS = ("add", "edit", "disable", "enable", "delete")
DECISIONS = ("accept", "decline")
CHECK_TYPES = frozenset({
    "forbid_tool",
    "quiet_hours",
    "max_per_day",
    "needs_confirm",
    "forbid_arg",
    "only_when_asked",
})
NEVER_BLOCKED_TOOLS = frozenset({
    "check_my_plan",
    "search_rules",
})

HHMM_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")
_WORD_RE = re.compile(r"[A-Za-z0-9]+")

# Test hooks: tests may replace NOW or EMBED_RUNNER without touching real clocks or llama-embedding.
NOW = time.time
EMBED_RUNNER = None

# Origin context for call-time enforcement (default "chat"; future routine runner R1 uses "routine").
_ORIGIN: contextvars.ContextVar[str] = contextvars.ContextVar("rivia_rules_origin", default="chat")

SCHEMA = """
create table if not exists rules(
    id integer primary key,
    kind text not null check (kind in ('hard', 'soft')),
    text text not null check (length(text) between 1 and 300),
    check_json text,
    source text not null check (source in ('jordan', 'suggestion')),
    active integer not null default 1 check (active in (0, 1)),
    created real not null,
    updated real not null,
    check (
        (kind = 'hard' and check_json is not null)
        or (kind = 'soft' and check_json is null)
    )
);

create table if not exists rules_log(
    id integer primary key,
    rule_id integer not null,
    action text not null check (action in ('add', 'edit', 'disable', 'enable', 'delete')),
    before_json text,
    after_json text,
    by text not null,
    at real not null,
    note text
);
create index if not exists rules_log_at on rules_log(at desc, id desc);

create table if not exists suggestions(
    id integer primary key,
    kind text not null check (kind in ('hard', 'soft')),
    text text not null check (length(text) between 1 and 300),
    check_json text,
    why text not null check (length(why) <= 300),
    at real not null,
    status text not null default 'pending' check (status in ('pending', 'accepted', 'declined')),
    decided_at real,
    check (
        (kind = 'hard' and check_json is not null)
        or (kind = 'soft' and check_json is null)
    )
);
create index if not exists suggestions_status on suggestions(status, id);

create virtual table if not exists rules_fts using fts5(
    text,
    content='rules',
    content_rowid='id'
);
create trigger if not exists rules_ai after insert on rules begin
    insert into rules_fts(rowid, text) values (new.id, new.text);
end;
create trigger if not exists rules_ad after delete on rules begin
    insert into rules_fts(rules_fts, rowid, text) values ('delete', old.id, old.text);
end;
create trigger if not exists rules_au after update of text on rules begin
    insert into rules_fts(rules_fts, rowid, text) values ('delete', old.id, old.text);
    insert into rules_fts(rowid, text) values (new.id, new.text);
end;

create table if not exists rule_vectors(
    rule_id integer primary key,
    model text not null,
    vec blob not null
);

create table if not exists counts(
    day text not null,
    tool text not null,
    n integer not null default 0,
    primary key (day, tool)
);
"""


class RuleError(Exception):
    def __init__(self, code: str, msg: str, status: int = 400):
        super().__init__(msg)
        self.code = code
        self.status = status


def current_origin() -> str:
    """Call origin for the current execution context ('chat' by default; R1 routines pass 'routine')."""
    return _ORIGIN.get()


@contextlib.contextmanager
def origin_context(origin: str):
    """Run a block with a rules evaluation origin such as 'chat', 'routine', 'goal', or 'agent'."""
    tok = _ORIGIN.set(str(origin or "chat"))
    try:
        yield
    finally:
        _ORIGIN.reset(tok)


def _now_ts(now=None) -> float:
    if now is None:
        return float(NOW())
    if isinstance(now, bool):
        raise RuleError("bad_time", "invalid timestamp")
    if isinstance(now, (int, float)):
        if not math.isfinite(now):
            raise RuleError("bad_time", "invalid timestamp")
        return float(now)
    if isinstance(now, datetime):
        d = now if now.tzinfo is not None else now.replace(tzinfo=rtime.TZ)
        return float(d.timestamp())
    if isinstance(now, str):
        try:
            return float(rtime.to_epoch(now, name="now"))
        except rtime.RiviaError as e:
            raise RuleError("bad_time", str(e)) from e
    raise RuleError("bad_time", "invalid timestamp")


def _rivia_root() -> str:
    return os.path.expanduser(os.environ.get("RIVIA_DIR", "~/rivia"))


def _owner_fields(owner: str | None) -> dict:
    """Return {'connector': ..., 'builtin': bool} for a rule owner ('rivia' -> connector=None, builtin=True)."""
    if owner == "rivia":
        return {"connector": None, "builtin": True}
    if owner is None:
        return {"connector": None, "builtin": False}
    return {"connector": owner, "builtin": False}


def _check_connector_format(connector: object) -> str:
    if not isinstance(connector, str) or not CONNECTOR_NAME_RE.match(connector):
        raise RuleError("bad_request", "connector must be 2-24 lowercase letters, digits or underscores")
    return connector


def db_path(connector: str) -> str:
    """Path to ~/rivia/connectors/<connector>/rules.db (with legacy folder fallback) without creating any file."""
    clean = _check_connector_format(connector)
    return compat.resolve_data_file(_rivia_root(), clean, "rules.db")


def _open_ro(connector: str) -> sqlite3.Connection | None:
    """Open rules.db read-only if it exists, else return None without creating any file."""
    path = db_path(connector)
    if not os.path.isfile(path):
        return None
    return sqlite3.connect("file:%s?mode=ro" % path, uri=True, timeout=5)


def _open_rw(connector: str) -> sqlite3.Connection:
    """Open rules.db via rivia_appkit.open_db(connector, 'rules.db') and ensure the schema exists."""
    import rivia_appkit as appkit

    clean = _check_connector_format(connector)
    con = appkit.open_db(clean, "rules.db")
    con.executescript(SCHEMA)
    return con


# ---------- Connector and tool ownership discovery (read-only) ----------

def _connector_tools_map() -> dict[str, dict[str, str]]:
    """Return {connector: {tool_name: kind ('reads'|'acts')}} for 'rivia' (built-ins) and every known connector."""
    import rivia_connectors as connectors
    import rivia_registry as registry

    out: dict[str, dict[str, str]] = {"rivia": {}}

    for entry in registry.all_entries():
        src = entry.source or ""
        if src.startswith("connector:"):
            cname = src[len("connector:"):]
            if CONNECTOR_NAME_RE.match(cname):
                out.setdefault(cname, {})[entry.name] = entry.kind
        else:
            out["rivia"][entry.name] = entry.kind

    loaded_connectors = list(getattr(connectors, "_CONNECTORS", ()) or ())
    if loaded_connectors:
        for rec in loaded_connectors:
            if not isinstance(rec, dict) or not rec.get("ok"):
                continue
            cname = rec.get("name")
            if not isinstance(cname, str) or not CONNECTOR_NAME_RE.match(cname):
                continue
            tmap = out.setdefault(cname, {})
            for t in rec.get("tool_defs") or ():
                if isinstance(t, dict) and isinstance(t.get("name"), str) and t["name"].strip():
                    kind = t.get("kind") if t.get("kind") in ("reads", "acts") else "reads"
                    tmap[t["name"].strip()] = kind
    elif connectors.connectors_enabled():
        root = connectors.connectors_dir()
        if os.path.isdir(root):
            try:
                entries = sorted(os.listdir(root))
            except OSError:
                entries = []
            for entry in entries:
                if entry.startswith(".") or entry == "__pycache__" or not CONNECTOR_NAME_RE.match(entry):
                    continue
                folder = os.path.join(root, entry)
                mpath = os.path.join(folder, "manifest.json")
                if not os.path.isdir(folder) or os.path.islink(folder) or not os.path.isfile(mpath) or os.path.islink(mpath):
                    continue
                try:
                    with open(mpath, encoding="utf-8") as fh:
                        raw = json.load(fh)
                except (OSError, ValueError):
                    continue
                if not isinstance(raw, dict) or raw.get("name") != entry or not isinstance(raw.get("tools"), list):
                    continue
                tmap = out.setdefault(entry, {})
                for t in raw["tools"]:
                    if isinstance(t, dict) and isinstance(t.get("name"), str) and t["name"].strip():
                        kind = t.get("kind") if t.get("kind") in ("reads", "acts") else "reads"
                        tmap[t["name"].strip()] = kind

    return out


def known_connectors() -> list[str]:
    """Sorted list of known connector names ('rivia' for built-ins plus known connectors)."""
    return sorted(_connector_tools_map().keys())


def _all_connectors_with_existing_dbs() -> list[str]:
    """Known connectors plus any valid connector folder under ~/rivia/connectors/ (or legacy) with rules.db."""
    found = set(_connector_tools_map().keys())
    for data_root in compat.existing_data_roots(_rivia_root()):
        if os.path.isdir(data_root):
            try:
                for entry in os.listdir(data_root):
                    if CONNECTOR_NAME_RE.match(entry) and os.path.isfile(os.path.join(data_root, entry, "rules.db")):
                        found.add(entry)
            except OSError:
                pass
    return sorted(found)


def _tool_owner(tool_name: str, cmap: dict[str, dict[str, str]] | None = None) -> tuple[str, str] | None:
    """Return (connector, kind) for tool_name, or None if unknown."""
    if not isinstance(tool_name, str) or not tool_name:
        return None
    mapping = _connector_tools_map() if cmap is None else cmap
    for cname, tools_dict in mapping.items():
        if tool_name in tools_dict:
            return cname, tools_dict[tool_name]
    return None


def connector_for_tool(tool_name: str) -> str | None:
    """Return the owning connector name for tool_name ('rivia' for built-ins), or None if unknown."""
    found = _tool_owner(tool_name)
    return found[0] if found else None


# ---------- Validation ----------

def _parse_hhmm(value: object, field: str) -> tuple[str, int]:
    if not isinstance(value, str) or not HHMM_RE.match(value):
        raise RuleError("bad_check", "%s must be HH:MM (00:00 to 23:59)" % field)
    h, m = int(value[:2]), int(value[3:5])
    return value, h * 60 + m


def chat_clock(value):
    """Accept conversational clock strings while leaving invalid values for validation."""
    if not isinstance(value, str):
        return value
    match = re.fullmatch(r"(\d{1,2})(?::([0-5]\d))?\s*(am|pm)?", value.strip(), re.I)
    if match:
        hour, minute, period = match.groups()
        hour = int(hour)
        if period and 1 <= hour <= 12:
            return f"{hour % 12 + (12 if period.lower() == 'pm' else 0):02d}:{minute or '00'}"
        if not period and minute and hour < 24:
            return f"{hour:02d}:{minute}"
    return value


def chat_check(check):
    if not isinstance(check, dict) or not isinstance(check.get("type"), str):
        return check
    clean = {**check, "type": check["type"].strip().lower().replace("-", "_").replace(" ", "_")}
    if clean["type"] == "quiet_hours":
        for key in ("start", "end"):
            if key in clean:
                clean[key] = chat_clock(clean[key])
        if isinstance(clean.get("tools"), str):
            clean["tools"] = [clean["tools"]]
    return clean


def _check_owned_tool(connector: str, tool: object, connector_tools: dict[str, str]) -> str:
    if not isinstance(tool, str) or not tool.strip():
        raise RuleError("bad_check", "tool must be a non-empty string")
    if tool in NEVER_BLOCKED_TOOLS:
        raise RuleError("bad_check", "tool %r cannot be restricted by a rule" % tool)
    if tool not in connector_tools:
        raise RuleError("bad_check", "tool %r does not belong to connector %r" % (tool, connector))
    return tool


def validate_check(connector: str, check: object, *, connector_tools: dict[str, str] | None = None) -> dict:
    """Validate and normalize a hard-rule check object (dict or JSON string). Raises RuleError on any violation."""
    if connector_tools is None:
        cmap = _connector_tools_map()
        clean_connector = _check_connector_format(connector)
        if clean_connector not in cmap:
            raise RuleError("unknown_connector", "unknown connector %r" % clean_connector, status=404)
        connector_tools = cmap[clean_connector]
    else:
        clean_connector = _check_connector_format(connector)

    if isinstance(check, str):
        try:
            obj = json.loads(check)
        except ValueError as e:
            raise RuleError("bad_check", "check_json is not valid JSON") from e
    elif isinstance(check, dict):
        obj = check
    else:
        raise RuleError("bad_check", "hard rule check must be a JSON object")

    if not isinstance(obj, dict):
        raise RuleError("bad_check", "hard rule check must be a JSON object")

    ctype = obj.get("type")
    if not isinstance(ctype, str) or ctype not in CHECK_TYPES:
        raise RuleError("bad_check", "unknown hard-rule type %r" % (ctype,))

    keys = set(obj.keys())

    if ctype == "forbid_tool":
        if keys != {"type", "tool"}:
            raise RuleError("bad_check", "forbid_tool requires exact keys: type, tool")
        t = _check_owned_tool(clean_connector, obj["tool"], connector_tools)
        return {"type": "forbid_tool", "tool": t}

    if ctype == "quiet_hours":
        if keys != {"type", "start", "end", "tools"}:
            raise RuleError("bad_check", "quiet_hours requires exact keys: type, start, end, tools")
        start_s, start_m = _parse_hhmm(obj["start"], "start")
        end_s, end_m = _parse_hhmm(obj["end"], "end")
        if start_m == end_m:
            raise RuleError("bad_check", "quiet_hours start and end must differ")
        raw_tools = obj["tools"]
        if not isinstance(raw_tools, list):
            raise RuleError("bad_check", "quiet_hours tools must be a list")
        norm_tools: list[str] = []
        for item in raw_tools:
            t = _check_owned_tool(clean_connector, item, connector_tools)
            if t not in norm_tools:
                norm_tools.append(t)
        return {"type": "quiet_hours", "start": start_s, "end": end_s, "tools": norm_tools}

    if ctype == "max_per_day":
        if keys != {"type", "tool", "n"}:
            raise RuleError("bad_check", "max_per_day requires exact keys: type, tool, n")
        t = _check_owned_tool(clean_connector, obj["tool"], connector_tools)
        n = obj["n"]
        if isinstance(n, bool) or not isinstance(n, int) or not (1 <= n <= MAX_DAILY_N):
            raise RuleError("bad_check", "max_per_day n must be an integer from 1 to %d" % MAX_DAILY_N)
        return {"type": "max_per_day", "tool": t, "n": n}

    if ctype == "needs_confirm":
        if keys != {"type", "tool"}:
            raise RuleError("bad_check", "needs_confirm requires exact keys: type, tool")
        t = _check_owned_tool(clean_connector, obj["tool"], connector_tools)
        if clean_connector == "rivia" or connector_tools.get(t) != "acts":
            raise RuleError("bad_check", "needs_confirm applies only to a connector acting tool")
        return {"type": "needs_confirm", "tool": t}

    if ctype == "forbid_arg":
        has_eq = "equals" in keys
        has_ct = "contains" in keys
        if has_eq == has_ct:
            raise RuleError("bad_check", "forbid_arg requires exactly one of equals or contains")
        want_keys = {"type", "tool", "arg", "equals" if has_eq else "contains"}
        if keys != want_keys:
            raise RuleError("bad_check", "forbid_arg has unexpected keys")
        t = _check_owned_tool(clean_connector, obj["tool"], connector_tools)
        arg = obj["arg"]
        if not isinstance(arg, str) or not (1 <= len(arg.strip()) <= 64) or any(ord(c) < 32 for c in arg):
            raise RuleError("bad_check", "forbid_arg arg must be a non-empty string (1-64 chars)")
        arg_clean = arg.strip()
        if has_eq:
            vals = obj["equals"]
            if not isinstance(vals, list) or not (1 <= len(vals) <= MAX_ARG_LIST):
                raise RuleError("bad_check", "forbid_arg equals must be a non-empty list (up to %d items)" % MAX_ARG_LIST)
            norm_vals = []
            for v in vals:
                if isinstance(v, str):
                    if not v.strip() or len(v) > MAX_ARG_VAL_LEN:
                        raise RuleError("bad_check", "forbid_arg equals strings must be 1-%d chars" % MAX_ARG_VAL_LEN)
                    norm_vals.append(v)
                elif isinstance(v, bool):
                    norm_vals.append(v)
                elif isinstance(v, (int, float)) and math.isfinite(v):
                    norm_vals.append(v)
                else:
                    raise RuleError("bad_check", "forbid_arg equals values must be strings, numbers or booleans")
            return {"type": "forbid_arg", "tool": t, "arg": arg_clean, "equals": norm_vals}
        subs = obj["contains"]
        if not isinstance(subs, list) or not (1 <= len(subs) <= MAX_ARG_LIST):
            raise RuleError("bad_check", "forbid_arg contains must be a non-empty list (up to %d items)" % MAX_ARG_LIST)
        norm_subs = []
        for s in subs:
            if not isinstance(s, str) or not s or len(s) > MAX_ARG_VAL_LEN:
                raise RuleError("bad_check", "forbid_arg contains items must be non-empty strings (1-%d chars)" % MAX_ARG_VAL_LEN)
            norm_subs.append(s)
        return {"type": "forbid_arg", "tool": t, "arg": arg_clean, "contains": norm_subs}

    if ctype == "only_when_asked":
        if keys != {"type", "tool"}:
            raise RuleError("bad_check", "only_when_asked requires exact keys: type, tool")
        t = _check_owned_tool(clean_connector, obj["tool"], connector_tools)
        return {"type": "only_when_asked", "tool": t}

    raise RuleError("bad_check", "unknown hard-rule type %r" % (ctype,))


def _validate_rule_fields(connector: str, kind: object, text: object, check: object) -> tuple[str, str, str, str | None]:
    clean_connector = _check_connector_format(connector)
    cmap = _connector_tools_map()
    if clean_connector not in cmap:
        raise RuleError("unknown_connector", "unknown connector %r" % clean_connector, status=404)
    if not isinstance(kind, str) or kind not in KINDS:
        raise RuleError("bad_value", "kind must be 'hard' or 'soft'")
    if not isinstance(text, str):
        raise RuleError("bad_value", "text must be a string (1-%d chars)" % TEXT_MAX)
    clean_text = text.strip()
    if not (TEXT_MIN <= len(clean_text) <= TEXT_MAX):
        raise RuleError("bad_value", "text must be 1-%d characters" % TEXT_MAX)
    if kind == "soft":
        if check is not None:
            raise RuleError("bad_check", "soft rules must not have check")
        check_json = None
    else:
        if check is None:
            raise RuleError("bad_check", "hard rules require check")
        norm_check = validate_check(clean_connector, check, connector_tools=cmap[clean_connector])
        check_json = json.dumps(norm_check, sort_keys=True, separators=(",", ":"))
    return clean_connector, kind, clean_text, check_json


def _validate_note(note: object) -> str | None:
    if note is None:
        return None
    if not isinstance(note, str):
        raise RuleError("bad_value", "note must be a string")
    clean = note.strip()
    if len(clean) > NOTE_MAX:
        raise RuleError("bad_value", "note must be at most %d characters" % NOTE_MAX)
    return clean or None


def _validate_id(value: object, name: str = "id") -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise RuleError("bad_request", "%s must be a positive integer" % name)
    return value


def _row_to_rule(row: tuple) -> dict:
    rid, kind, text, check_json, source, active, created, updated = row
    chk = None
    if check_json is not None:
        try:
            chk = json.loads(check_json)
        except ValueError:
            chk = None
    return {
        "id": int(rid),
        "kind": kind,
        "text": text,
        "check": chk,
        "source": source,
        "active": bool(active),
        "created": created,
        "updated": updated,
    }


def _snapshot_json(rule_dict: dict | None) -> str | None:
    if rule_dict is None:
        return None
    return json.dumps(rule_dict, sort_keys=True, separators=(",", ":"))


# ---------- Embedding helpers (bge-small via rivia_embed, FTS5 fallback) ----------

def _embed_texts(texts: list[str], runner=None, *, allow_subprocess: bool = True) -> list[list[float]] | None:
    if not texts:
        return []
    import rivia_embed as embed

    eff_runner = runner if runner is not None else EMBED_RUNNER
    if eff_runner is None:
        if not allow_subprocess:
            return None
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


def _index_one_rule(connector: str, rule_id: int, text: str, *, runner=None) -> bool:
    """Best-effort index one rule into rule_vectors after a rule write commits. Never raises."""
    try:
        import rivia_embed as embed

        vecs = _embed_texts([text], runner=runner)
        if not vecs:
            return False
        path = db_path(connector)
        if not os.path.isfile(path):
            return False
        con = _open_rw(connector)
        try:
            con.execute("begin immediate")
            try:
                still = con.execute("select text from rules where id = ?", (rule_id,)).fetchone()
                if still and still[0] == text:
                    con.execute(
                        "insert or replace into rule_vectors(rule_id, model, vec) values (?, ?, ?)",
                        (rule_id, embed.MODEL_NAME, embed._pack(vecs[0])),
                    )
                con.execute("commit")
            except Exception:
                con.execute("rollback")
                raise
        finally:
            con.close()
        return True
    except Exception:  # noqa: BLE001
        return False


def _ensure_rule_vectors(
    connector: str,
    rules_rows: list[tuple[int, str]],
    *,
    runner=None,
    allow_subprocess: bool = True,
) -> dict[int, object]:
    """Return {rule_id: unpacked_vec} for rules_rows, embedding any missing rows via rivia_embed.embed.
    Returns {} if embedding is unavailable."""
    if not rules_rows:
        return {}
    import rivia_embed as embed

    have: dict[int, object] = {}
    ro = _open_ro(connector)
    if ro is None:
        return {}
    try:
        try:
            for rid, blob in ro.execute(
                "select rule_id, vec from rule_vectors where model = ?",
                (embed.MODEL_NAME,),
            ).fetchall():
                have[int(rid)] = embed._unpack(blob)
        except sqlite3.OperationalError:
            pass
    finally:
        ro.close()

    wanted_ids = {int(rid) for rid, _ in rules_rows}
    todo = [(int(rid), text) for rid, text in rules_rows if int(rid) not in have]
    if todo:
        vecs = _embed_texts([t for _, t in todo], runner=runner, allow_subprocess=allow_subprocess)
        if vecs is not None:
            new_rows = []
            for (rid, _text), v in zip(todo, vecs):
                packed = embed._pack(v)
                have[rid] = embed._unpack(packed)
                new_rows.append((rid, embed.MODEL_NAME, packed))
            if new_rows and os.path.isfile(db_path(connector)):
                try:
                    rw = _open_rw(connector)
                    try:
                        rw.execute("begin immediate")
                        try:
                            rw.executemany(
                                "insert or replace into rule_vectors(rule_id, model, vec) values (?, ?, ?)",
                                new_rows,
                            )
                            rw.execute("commit")
                        except Exception:
                            rw.execute("rollback")
                            raise
                    finally:
                        rw.close()
                except sqlite3.Error:
                    pass
    return {rid: vec for rid, vec in have.items() if rid in wanted_ids}


def _fts_query(text: str, max_terms: int = 16) -> str:
    """Safe FTS5 OR query from free text (no FTS syntax characters ever reach MATCH)."""
    words: list[str] = []
    seen: set[str] = set()
    raw_words = [w.lower() for w in _WORD_RE.findall(text or "")]
    chosen = [w for w in raw_words if len(w) >= 2] or raw_words
    for w in chosen:
        if w in seen:
            continue
        seen.add(w)
        if len(w) >= 4:
            words.append('"%s"*' % w)
        else:
            words.append('"%s"' % w)
        if len(words) >= max_terms:
            break
    return " OR ".join(words)


# ---------- Single rule-write function (atomic with rules_log) ----------

def rule_snapshot(connector, rule_id, *, con=None, schema="main"):
    """Read a rule and its latest log entry together, including edits that restore its old text."""
    if con is None:
        current = _open_ro(connector)
        if current is None:
            return None
        try:
            return rule_snapshot(connector, rule_id, con=current)
        finally:
            current.close()
    if not re.fullmatch(r"main|move_[0-9]+", schema):
        raise ValueError("Invalid rule database alias")
    row = con.execute(
        f"select id, kind, text, check_json, source, active, created, updated, "
        f"(select max(id) from {schema}.rules_log where rule_id = ?) "
        f"from {schema}.rules where id = ?", (rule_id, rule_id),
    ).fetchone()
    return {**_row_to_rule(row[:-1]), "revision": row[-1]} if row else None


def write_rule(
    connector: str,
    action: str,
    *,
    rule_id: int | None = None,
    kind: str | None = None,
    text: str | None = None,
    check: dict | str | None = None,
    source: str = "jordan",
    by: str = DOOR,
    note: str | None = None,
    now=None,
    con: sqlite3.Connection | None = None,
    in_transaction: bool = False,
    schema: str = "main",
) -> dict | None:
    """The single writer for the `rules` table. Always writes one `rules_log` row in the same transaction.

    Actions: 'add', 'edit', 'disable', 'enable', 'delete'.
    Returns the rule dict after the change (or None on 'delete').
    """
    if by != DOOR:
        raise RuleError("not_allowed", "only Jordan's app can change rules", status=403)
    if action not in ACTIONS:
        raise RuleError("bad_request", "action must be one of: add, edit, disable, enable, delete")
    if schema != "main" and (con is None or not in_transaction or not re.fullmatch(r"move_[0-9]+", schema)):
        raise ValueError("Invalid rule database alias")
    table, log, vectors = (f"{schema}.{name}" for name in ("rules", "rules_log", "rule_vectors"))
    clean_connector = _check_connector_format(connector)
    cmap = _connector_tools_map()
    if clean_connector not in cmap:
        raise RuleError("unknown_connector", "unknown connector %r" % clean_connector, status=404)
    clean_note = _validate_note(note)
    ts = _now_ts(now)

    if action == "add":
        if source not in SOURCES:
            raise RuleError("bad_value", "source must be 'jordan' or 'suggestion'")
        _, norm_kind, norm_text, norm_check_json = _validate_rule_fields(clean_connector, kind, text, check)
    else:
        rid = _validate_id(rule_id, "id")
        if con is None and not os.path.isfile(db_path(clean_connector)):
            raise RuleError("not_found", "no such rule", status=404)

    own_con = con is None
    if own_con:
        con = _open_rw(clean_connector)

    result_rule: dict | None = None
    index_target: tuple[int, str] | None = None
    try:
        if not in_transaction:
            con.execute("begin immediate")
        try:
            if action == "add":
                cur = con.execute(
                    f"insert into {table}(kind, text, check_json, source, active, created, updated) "
                    "values (?, ?, ?, ?, 1, ?, ?)",
                    (norm_kind, norm_text, norm_check_json, source, ts, ts),
                )
                new_id = int(cur.lastrowid)
                row = con.execute(
                    f"select id, kind, text, check_json, source, active, created, updated from {table} where id = ?",
                    (new_id,),
                ).fetchone()
                result_rule = _row_to_rule(row)
                con.execute(
                    f"insert into {log}(rule_id, action, before_json, after_json, by, at, note) "
                    "values (?, 'add', ?, ?, ?, ?, ?)",
                    (new_id, None, _snapshot_json(result_rule), by, ts, clean_note),
                )
                index_target = (new_id, norm_text)
            else:
                row = con.execute(
                    f"select id, kind, text, check_json, source, active, created, updated from {table} where id = ?",
                    (rid,),
                ).fetchone()
                if row is None:
                    raise RuleError("not_found", "no such rule", status=404)
                before_rule = _row_to_rule(row)

                if action == "edit":
                    if text is None and kind is None and check is None:
                        raise RuleError("bad_request", "edit requires at least one of text, kind, or check")
                    new_kind = kind if kind is not None else before_rule["kind"]
                    new_text = text if text is not None else before_rule["text"]
                    if new_kind == "soft":
                        new_check = check  # must be None
                    else:
                        new_check = check if check is not None else before_rule["check"]
                    _, norm_kind, norm_text, norm_check_json = _validate_rule_fields(
                        clean_connector, new_kind, new_text, new_check
                    )
                    con.execute(
                        f"update {table} set kind = ?, text = ?, check_json = ?, updated = ? where id = ?",
                        (norm_kind, norm_text, norm_check_json, ts, rid),
                    )
                    con.execute(f"delete from {vectors} where rule_id = ?", (rid,))
                    after_row = con.execute(
                        f"select id, kind, text, check_json, source, active, created, updated from {table} where id = ?",
                        (rid,),
                    ).fetchone()
                    result_rule = _row_to_rule(after_row)
                    con.execute(
                        f"insert into {log}(rule_id, action, before_json, after_json, by, at, note) "
                        "values (?, 'edit', ?, ?, ?, ?, ?)",
                        (rid, _snapshot_json(before_rule), _snapshot_json(result_rule), by, ts, clean_note),
                    )
                    index_target = (rid, norm_text)
                elif action == "disable":
                    con.execute(f"update {table} set active = 0, updated = ? where id = ?", (ts, rid))
                    after_row = con.execute(
                        f"select id, kind, text, check_json, source, active, created, updated from {table} where id = ?",
                        (rid,),
                    ).fetchone()
                    result_rule = _row_to_rule(after_row)
                    con.execute(
                        f"insert into {log}(rule_id, action, before_json, after_json, by, at, note) "
                        "values (?, 'disable', ?, ?, ?, ?, ?)",
                        (rid, _snapshot_json(before_rule), _snapshot_json(result_rule), by, ts, clean_note),
                    )
                elif action == "enable":
                    con.execute(f"update {table} set active = 1, updated = ? where id = ?", (ts, rid))
                    after_row = con.execute(
                        f"select id, kind, text, check_json, source, active, created, updated from {table} where id = ?",
                        (rid,),
                    ).fetchone()
                    result_rule = _row_to_rule(after_row)
                    con.execute(
                        f"insert into {log}(rule_id, action, before_json, after_json, by, at, note) "
                        "values (?, 'enable', ?, ?, ?, ?, ?)",
                        (rid, _snapshot_json(before_rule), _snapshot_json(result_rule), by, ts, clean_note),
                    )
                elif action == "delete":
                    con.execute(f"delete from {vectors} where rule_id = ?", (rid,))
                    con.execute(f"delete from {table} where id = ?", (rid,))
                    result_rule = None
                    con.execute(
                        f"insert into {log}(rule_id, action, before_json, after_json, by, at, note) "
                        "values (?, 'delete', ?, ?, ?, ?, ?)",
                        (rid, _snapshot_json(before_rule), None, by, ts, clean_note),
                    )
            if not in_transaction:
                con.execute("commit")
        except Exception:
            if not in_transaction:
                con.execute("rollback")
            raise
    finally:
        if own_con:
            con.close()

    if index_target is not None and not in_transaction:
        _index_one_rule(clean_connector, index_target[0], index_target[1])

    return result_rule


def add_rule(connector: str, kind: str, text: str, check=None, *, source: str = "jordan", by: str = DOOR, note=None, now=None) -> dict:
    return write_rule(connector, "add", kind=kind, text=text, check=check, source=source, by=by, note=note, now=now)


def edit_rule(connector: str, rule_id: int, *, kind=None, text=None, check=None, by: str = DOOR, note=None, now=None) -> dict:
    return write_rule(connector, "edit", rule_id=rule_id, kind=kind, text=text, check=check, by=by, note=note, now=now)


def disable_rule(connector: str, rule_id: int, *, by: str = DOOR, note=None, now=None) -> dict:
    return write_rule(connector, "disable", rule_id=rule_id, by=by, note=note, now=now)


def enable_rule(connector: str, rule_id: int, *, by: str = DOOR, note=None, now=None) -> dict:
    return write_rule(connector, "enable", rule_id=rule_id, by=by, note=note, now=now)


def delete_rule(connector: str, rule_id: int, *, by: str = DOOR, note=None, now=None) -> None:
    write_rule(connector, "delete", rule_id=rule_id, by=by, note=note, now=now)


# ---------- Suggestions ----------

def add_suggestion(connector: str, kind: str, text: str, why: str, check=None, *, replaces=None, now=None) -> dict:
    """Store a PENDING rule suggestion from Rivia. Validated like a real rule; cap 10 pending per connector.
    Never creates or activates a rule."""
    clean_connector, norm_kind, norm_text, norm_check_json = _validate_rule_fields(connector, kind, text, check)
    if not isinstance(why, str):
        raise RuleError("bad_value", "why must be a string (1-%d chars)" % WHY_MAX)
    clean_why = why.strip()
    if not (1 <= len(clean_why) <= WHY_MAX):
        raise RuleError("bad_value", "why must be 1-%d characters" % WHY_MAX)
    if replaces is not None and (not isinstance(replaces, list) or len(replaces) > PENDING_CAP
                                or any(type(item) is not int or not 0 < item < 2**63 for item in replaces)):
        raise RuleError("bad_value", "Choose up to ten waiting suggestion numbers to replace.")
    ts = _now_ts(now)

    con = _open_rw(clean_connector)
    try:
        con.execute("begin immediate")
        try:
            if replaces:
                con.executemany("update suggestions set status='declined', decided_at=? where id=? and status='pending'",
                                [(ts, sid) for sid in replaces])
            pending_n = con.execute("select count(*) from suggestions where status = 'pending'").fetchone()[0]
            if pending_n >= PENDING_CAP:
                raise RuleError(
                    "too_many_pending",
                    "connector %r already has %d pending suggestions" % (clean_connector, PENDING_CAP),
                    status=409,
                )
            cur = con.execute(
                "insert into suggestions(kind, text, check_json, why, at, status, decided_at) "
                "values (?, ?, ?, ?, ?, 'pending', null)",
                (norm_kind, norm_text, norm_check_json, clean_why, ts),
            )
            sid = int(cur.lastrowid)
            con.execute("commit")
        except Exception:
            con.execute("rollback")
            raise
    finally:
        con.close()

    return {
        "id": sid,
        **_owner_fields(clean_connector),
        "kind": norm_kind,
        "text": norm_text,
        "check": json.loads(norm_check_json) if norm_check_json is not None else None,
        "why": clean_why,
        "at": ts,
        "status": "pending",
    }


def withdraw_suggestion(connector: str, suggestion_id: int, *, now=None) -> dict:
    """All entries in suggestions are Rivia's. A withdrawal can only close a pending one."""
    import rivia_taint

    if current_origin() != "chat" or rivia_taint.is_tainted(now=now):
        raise RuleError("not_allowed", "You can only take back a suggestion in chat before reading outside text.", status=403)
    return _decide_suggestion(connector, suggestion_id, "decline", by="rivia", now=now)


def decide_suggestion(connector: str, suggestion_id: int, decision: str, *, by: str = DOOR, now=None) -> dict:
    """Accept or decline a pending suggestion (Jordan only, door 'app_button').
    Accepting creates the rule (source='suggestion') through write_rule() in the same transaction."""
    if by != DOOR:
        raise RuleError("not_allowed", "only Jordan's app can decide rule suggestions", status=403)
    return _decide_suggestion(connector, suggestion_id, decision, by=by, now=now)


def _decide_suggestion(connector, suggestion_id, decision, *, by, now):
    clean_connector = _check_connector_format(connector)
    cmap = _connector_tools_map()
    if clean_connector not in cmap:
        raise RuleError("unknown_connector", "unknown connector %r" % clean_connector, status=404)
    sid = _validate_id(suggestion_id, "id")
    if decision not in DECISIONS:
        raise RuleError("bad_value", "decision must be 'accept' or 'decline'")
    if not os.path.isfile(db_path(clean_connector)):
        raise RuleError("not_found", "no such suggestion", status=404)

    ts = _now_ts(now)
    created_rule: dict | None = None
    con = _open_rw(clean_connector)
    try:
        con.execute("begin immediate")
        try:
            row = con.execute(
                "select id, kind, text, check_json, why, at, status from suggestions where id = ?",
                (sid,),
            ).fetchone()
            if row is None:
                raise RuleError("not_found", "no such suggestion", status=404)
            _id, s_kind, s_text, s_check_json, _why, _at, status = row
            if status != "pending":
                raise RuleError("already_decided", "suggestion already %s" % status, status=409)

            if decision == "decline":
                con.execute(
                    "update suggestions set status = 'declined', decided_at = ? where id = ? and status = 'pending'",
                    (ts, sid),
                )
            else:
                s_check = json.loads(s_check_json) if s_check_json is not None else None
                created_rule = write_rule(
                    clean_connector,
                    "add",
                    kind=s_kind,
                    text=s_text,
                    check=s_check,
                    source="suggestion",
                    by=by,
                    note="accepted suggestion #%d" % sid,
                    now=ts,
                    con=con,
                    in_transaction=True,
                )
                con.execute(
                    "update suggestions set status = 'accepted', decided_at = ? where id = ? and status = 'pending'",
                    (ts, sid),
                )
            con.execute("commit")
        except Exception:
            con.execute("rollback")
            raise
    finally:
        con.close()

    if created_rule is not None:
        _index_one_rule(clean_connector, created_rule["id"], created_rule["text"])

    out = {
        **_owner_fields(clean_connector),
        "id": sid,
        "decision": decision,
        "status": "accepted" if decision == "accept" else "declined",
    }
    if created_rule is not None:
        out["rule"] = created_rule
    return out


# ---------- Read-only queries (never create rules.db) ----------

def list_rules(connector: str, *, active_only: bool = False) -> list[dict]:
    """Read rules for one connector. Missing rules.db returns [] without creating a file."""
    con = _open_ro(connector)
    if con is None:
        return []
    try:
        sql = "select id, kind, text, check_json, source, active, created, updated from rules"
        if active_only:
            sql += " where active = 1"
        sql += " order by id asc"
        try:
            rows = con.execute(sql).fetchall()
        except sqlite3.OperationalError:
            return []
        return [_row_to_rule(r) for r in rows]
    finally:
        con.close()


def list_suggestions(connector: str, *, status: str | None = "pending") -> list[dict]:
    """Read suggestions for one connector (default: pending only). Missing rules.db returns []."""
    con = _open_ro(connector)
    if con is None:
        return []
    try:
        try:
            if status is None:
                rows = con.execute(
                    "select id, kind, text, check_json, why, at, status, decided_at from suggestions order by id asc"
                ).fetchall()
            else:
                rows = con.execute(
                    "select id, kind, text, check_json, why, at, status, decided_at "
                    "from suggestions where status = ? order by id asc",
                    (status,),
                ).fetchall()
        except sqlite3.OperationalError:
            return []
        out = []
        for sid, kind, text, check_json, why, at, st, decided_at in rows:
            chk = None
            if check_json is not None:
                try:
                    chk = json.loads(check_json)
                except ValueError:
                    chk = None
            out.append({
                "id": int(sid),
                "kind": kind,
                "text": text,
                "check": chk,
                "why": why,
                "at": at,
                "status": st,
                "decided_at": decided_at,
            })
        return out
    finally:
        con.close()


def list_log(connector: str, *, limit: int = MAX_LOG_ROWS) -> list[dict]:
    """Last `limit` rows of rules_log for one connector, newest first. Missing rules.db returns []."""
    con = _open_ro(connector)
    if con is None:
        return []
    try:
        try:
            rows = con.execute(
                "select id, rule_id, action, before_json, after_json, by, at, note "
                "from rules_log order by id desc limit ?",
                (max(1, int(limit)),),
            ).fetchall()
        except sqlite3.OperationalError:
            return []
        out = []
        for lid, rid, action, before_json, after_json, by, at, note in rows:
            out.append({
                "id": int(lid),
                "rule_id": int(rid),
                "action": action,
                "before": json.loads(before_json) if before_json else None,
                "after": json.loads(after_json) if after_json else None,
                "by": by,
                "at": at,
                "note": note,
            })
        return out
    finally:
        con.close()


def _connector_counts(connector: str) -> dict[str, int]:
    """Active hard count, active soft count, and pending suggestion count for one connector. Never creates rules.db."""
    con = _open_ro(connector)
    if con is None:
        return {"hard": 0, "soft": 0, "pending": 0}
    try:
        try:
            hard_n = con.execute("select count(*) from rules where active = 1 and kind = 'hard'").fetchone()[0]
            soft_n = con.execute("select count(*) from rules where active = 1 and kind = 'soft'").fetchone()[0]
        except sqlite3.OperationalError:
            hard_n, soft_n = 0, 0
        try:
            pend_n = con.execute("select count(*) from suggestions where status = 'pending'").fetchone()[0]
        except sqlite3.OperationalError:
            pend_n = 0
        return {"hard": int(hard_n), "soft": int(soft_n), "pending": int(pend_n)}
    finally:
        con.close()


def hub_status() -> dict[str, dict[str, int]]:
    """Hub status 'rules' section: per connector, counts of active hard/soft rules and pending suggestions. No rule text."""
    return {c: _connector_counts(c) for c in _all_connectors_with_existing_dbs()}


def screen_view(connector: str | None = None) -> dict:
    """Data for GET /phone/v1/screens/connector_rules (with or without ?connector=C). Never creates rules.db."""
    if connector is None or connector == "":
        connectors_list = []
        for c in _all_connectors_with_existing_dbs():
            cnt = _connector_counts(c)
            connectors_list.append({
                **_owner_fields(c),
                "hard": cnt["hard"],
                "soft": cnt["soft"],
                "pending": cnt["pending"],
            })
        return {"ok": True, "connectors": connectors_list}

    clean = _check_connector_format(connector)
    if clean not in _connector_tools_map():
        raise RuleError("unknown_connector", "unknown connector %r" % clean, status=404)
    return {
        "ok": True,
        **_owner_fields(clean),
        "rules": list_rules(clean),
        "suggestions": list_suggestions(clean, status="pending"),
        "log": list_log(clean, limit=MAX_LOG_ROWS),
    }


# ---------- Search (meaning via bge-small + FTS5 fallback) ----------

def _fts_search_connector(connector: str, query: str, *, kind: str | None = None, limit: int = 20) -> list[tuple[int, str, str, float]]:
    """Return [(id, kind, text, bm25_score)] for active rules matching FTS query."""
    q = _fts_query(query)
    if not q:
        return []
    con = _open_ro(connector)
    if con is None:
        return []
    try:
        try:
            if kind is None:
                rows = con.execute(
                    "select r.id, r.kind, r.text, bm25(rules_fts) "
                    "from rules_fts f join rules r on r.id = f.rowid "
                    "where rules_fts match ? and r.active = 1 "
                    "order by bm25(rules_fts), r.id asc limit ?",
                    (q, int(limit)),
                ).fetchall()
            else:
                rows = con.execute(
                    "select r.id, r.kind, r.text, bm25(rules_fts) "
                    "from rules_fts f join rules r on r.id = f.rowid "
                    "where rules_fts match ? and r.active = 1 and r.kind = ? "
                    "order by bm25(rules_fts), r.id asc limit ?",
                    (q, kind, int(limit)),
                ).fetchall()
            return [(int(r[0]), r[1], r[2], float(r[3])) for r in rows]
        except sqlite3.OperationalError:
            return []
    finally:
        con.close()


def search_rules(
    query: str,
    connector: str | None = None,
    *,
    limit: int = MAX_SEARCH_RESULTS,
    runner=None,
    min_score: float | None = None,
) -> list[dict]:
    """Search active rules by meaning (bge-small) plus FTS5 text, max 10: [{connector, builtin, id, kind, text}].
    When embed returns None, meaning search is skipped and FTS5 is used."""
    import rivia_embed as embed

    try:
        lim = int(limit)
    except (TypeError, ValueError):
        lim = MAX_SEARCH_RESULTS
    lim = max(1, min(lim, MAX_SEARCH_RESULTS))
    q_text = query.strip() if isinstance(query, str) else ""
    threshold = embed.MIN_SCORE if min_score is None else float(min_score)

    if connector is not None and connector != "":
        if not isinstance(connector, str) or not CONNECTOR_NAME_RE.match(connector):
            return []
        owners = [connector] if os.path.isfile(db_path(connector)) else []
    else:
        owners = [c for c in _all_connectors_with_existing_dbs() if os.path.isfile(db_path(c))]

    if not owners:
        return []

    if not q_text:
        out: list[dict] = []
        for c in owners:
            for r in list_rules(c, active_only=True):
                out.append({**_owner_fields(c), "id": r["id"], "kind": r["kind"], "text": r["text"]})
                if len(out) >= lim:
                    return out
        return out

    # Collect active rules per connector and FTS matches.
    active_by_connector: dict[str, list[dict]] = {}
    fts_hits: list[tuple[float, str, int, str, str]] = []
    for c in owners:
        active = list_rules(c, active_only=True)
        if not active:
            continue
        active_by_connector[c] = active
        for rid, kind, text, bm in _fts_search_connector(c, q_text, limit=lim * 2):
            fts_hits.append((bm, c, rid, kind, text))

    if not active_by_connector:
        return []

    # Try meaning search via rivia_embed.embed.
    meaning_hits: list[tuple[float, str, int, str, str]] = []
    q_vecs = _embed_texts([embed.QUERY_PREFIX + q_text], runner=runner)
    if q_vecs:
        qv = q_vecs[0]
        for c, rules_list in active_by_connector.items():
            vec_map = _ensure_rule_vectors(c, [(r["id"], r["text"]) for r in rules_list], runner=runner)
            for r in rules_list:
                rv = vec_map.get(r["id"])
                if rv is None:
                    continue
                score = sum(a * b for a, b in zip(qv, rv))
                if not math.isnan(score) and score >= threshold:
                    meaning_hits.append((score, c, r["id"], r["kind"], r["text"]))

    out = []
    seen: set[tuple[str, int]] = set()
    if meaning_hits:
        meaning_hits.sort(key=lambda item: (-item[0], item[1], item[2]))
        for _score, c, rid, kind, text in meaning_hits:
            if (c, rid) in seen:
                continue
            seen.add((c, rid))
            out.append({**_owner_fields(c), "id": rid, "kind": kind, "text": text})
            if len(out) >= lim:
                return out

    fts_hits.sort(key=lambda item: (item[0], item[1], item[2]))
    for _bm, c, rid, kind, text in fts_hits:
        if (c, rid) in seen:
            continue
        seen.add((c, rid))
        out.append({**_owner_fields(c), "id": rid, "kind": kind, "text": text})
        if len(out) >= lim:
            return out

    return out


# ---------- One shared plain-code hard-rule checker ----------

def _in_quiet_hours(cur_min: int, start_s: str, end_s: str) -> bool:
    s_min = int(start_s[:2]) * 60 + int(start_s[3:5])
    e_min = int(end_s[:2]) * 60 + int(end_s[3:5])
    if s_min < e_min:
        return s_min <= cur_min < e_min
    return cur_min >= s_min or cur_min < e_min


def _forbid_arg_matches(chk: dict, args: dict) -> bool:
    arg = chk["arg"]
    if arg not in args:
        return False
    actual = args[arg]
    if actual is None:
        return False

    if "equals" in chk:
        targets = {str(v).strip().lower() for v in chk["equals"]}
        if isinstance(actual, (list, tuple)):
            for item in actual:
                if item is not None and str(item).strip().lower() in targets:
                    return True
            return str(actual).strip().lower() in targets
        return str(actual).strip().lower() in targets

    if "contains" in chk:
        needles = [s.lower() for s in chk["contains"]]
        if isinstance(actual, (list, tuple)):
            haystacks = [str(item).lower() for item in actual if item is not None]
            haystacks.append(" ".join(haystacks))
        elif isinstance(actual, dict):
            haystacks = [json.dumps(actual, sort_keys=True).lower()]
        else:
            haystacks = [str(actual).lower()]
        return any(needle in hay for hay in haystacks for needle in needles)

    return False


def _read_day_count(connector: str, day: str, tool_name: str) -> int:
    con = _open_ro(connector)
    if con is None:
        return 0
    try:
        try:
            row = con.execute("select n from counts where day = ? and tool = ?", (day, tool_name)).fetchone()
            return int(row[0]) if row else 0
        except sqlite3.OperationalError:
            return 0
    finally:
        con.close()


def _reserve_day_count(connector: str, day: str, tool_name: str, max_rules: list[tuple[int, str, int]]) -> tuple[int, str, int] | None:
    """Atomically verify all active max_per_day rules for (connector, day, tool_name) and increment counts by 1.
    Returns None if allowed and counted, or (rule_id, rule_text, limit_n) of the first blocking rule."""
    con = _open_rw(connector)
    try:
        con.execute("begin immediate")
        try:
            row = con.execute("select n from counts where day = ? and tool = ?", (day, tool_name)).fetchone()
            current = int(row[0]) if row else 0
            for rid, rtext, limit_n in max_rules:
                if current >= limit_n:
                    con.execute("rollback")
                    return (rid, rtext, limit_n)
            con.execute(
                "insert into counts(day, tool, n) values (?, ?, 1) "
                "on conflict(day, tool) do update set n = n + 1",
                (day, tool_name),
            )
            con.execute("commit")
            return None
        except Exception:
            con.execute("rollback")
            raise
    finally:
        con.close()


def _step_query_text(steps: list) -> str:
    parts: list[str] = []
    for step in steps:
        if not isinstance(step, dict):
            continue
        t = step.get("tool")
        if isinstance(t, str) and t.strip():
            parts.append(t.strip())
            parts.append(t.strip().replace("_", " "))
        args = step.get("args")
        if isinstance(args, dict):
            for k, v in args.items():
                if isinstance(k, str) and k.strip():
                    parts.append(k.strip())
                if isinstance(v, (str, int, float, bool)):
                    parts.append(str(v))
                elif isinstance(v, (list, tuple)):
                    for item in v[:10]:
                        if isinstance(item, (str, int, float, bool)):
                            parts.append(str(item))
    return " ".join(parts)[:1000]


def _soft_reminders(
    touched_connectors: list[str],
    query_text: str,
    *,
    limit: int = MAX_REMINDERS,
    runner=None,
    allow_subprocess_embed: bool = True,
) -> list[dict]:
    """Up to `limit` (5) active SOFT rules of touched_connectors, best matches by meaning (FTS when meaning is off)."""
    import rivia_embed as embed

    soft_by_connector: dict[str, list[dict]] = {}
    for c in touched_connectors:
        softs = [r for r in list_rules(c, active_only=True) if r["kind"] == "soft"]
        if softs:
            soft_by_connector[c] = softs
    if not soft_by_connector:
        return []

    q_text = query_text.strip()
    fts_order: list[tuple[float, str, int, str]] = []
    if q_text:
        for c in soft_by_connector:
            for rid, _kind, text, bm in _fts_search_connector(c, q_text, kind="soft", limit=limit * 2):
                fts_order.append((bm, c, rid, text))
        fts_order.sort(key=lambda item: (item[0], item[1], item[2]))

    meaning_scores: dict[tuple[str, int], float] = {}
    if q_text:
        q_vecs = _embed_texts([embed.QUERY_PREFIX + q_text], runner=runner, allow_subprocess=allow_subprocess_embed)
        if q_vecs:
            qv = q_vecs[0]
            for c, softs in soft_by_connector.items():
                vec_map = _ensure_rule_vectors(
                    c,
                    [(r["id"], r["text"]) for r in softs],
                    runner=runner,
                    allow_subprocess=allow_subprocess_embed,
                )
                for r in softs:
                    rv = vec_map.get(r["id"])
                    if rv is not None:
                        s = sum(a * b for a, b in zip(qv, rv))
                        if not math.isnan(s):
                            meaning_scores[(c, r["id"])] = s

    out: list[dict] = []
    seen: set[tuple[str, int]] = set()

    if meaning_scores:
        # Meaning-scored active soft rules first (highest similarity first).
        all_scored = []
        for c, softs in soft_by_connector.items():
            for r in softs:
                if (c, r["id"]) in meaning_scores:
                    all_scored.append((meaning_scores[(c, r["id"])], c, r["id"], r["text"]))
        all_scored.sort(key=lambda item: (-item[0], item[1], item[2]))
        for score, c, rid, text in all_scored:
            if score >= embed.MIN_SCORE:
                seen.add((c, rid))
                out.append({**_owner_fields(c), "rule_id": rid, "rule": text})
                if len(out) >= limit:
                    return out

    # Next: FTS matches not yet included.
    for _bm, c, rid, text in fts_order:
        if (c, rid) in seen:
            continue
        seen.add((c, rid))
        out.append({**_owner_fields(c), "rule_id": rid, "rule": text})
        if len(out) >= limit:
            return out

    # Finally: remaining active soft rules of touched connectors (by meaning score if present, else connector/id).
    remaining = []
    for c, softs in soft_by_connector.items():
        for r in softs:
            if (c, r["id"]) not in seen:
                remaining.append((meaning_scores.get((c, r["id"]), -1.0), c, r["id"], r["text"]))
    remaining.sort(key=lambda item: (-item[0], item[1], item[2]))
    for _score, c, rid, text in remaining:
        out.append({**_owner_fields(c), "rule_id": rid, "rule": text})
        if len(out) >= limit:
            break

    return out


def evaluate(
    steps: list[dict],
    *,
    now=None,
    origin: str = "chat",
    count: bool = False,
    already_counted: bool = False,
) -> dict:
    """Evaluate a list of planned tool steps against active hard rules (and collect soft-rule reminders).

    Plain code only, never a model. Used by both check_my_plan (count=False) and call-time guards (count=True).
    Returns {"allowed": bool, "blocked": [...], "reminders": [...], "needs_confirm": [...]}.
    """
    if not isinstance(steps, (list, tuple)):
        return {
            "allowed": False,
            "blocked": [{"step": 0, **_owner_fields(None), "rule_id": None, "rule": "", "why": "steps must be a list"}],
            "reminders": [],
            "needs_confirm": [],
        }
    if len(steps) > MAX_EVAL_STEPS:
        return {
            "allowed": False,
            "blocked": [{
                "step": 0,
                **_owner_fields(None),
                "rule_id": None,
                "rule": "",
                "why": "too many steps (max %d)" % MAX_EVAL_STEPS,
            }],
            "reminders": [],
            "needs_confirm": [],
        }

    base_ts = _now_ts(now)
    cmap = _connector_tools_map()
    hard_cache: dict[str, list[dict]] = {}
    sim_counts: dict[tuple[str, str, str], int] = {}
    touched_connectors: list[str] = []
    blocked: list[dict] = []
    needs_confirm: list[dict] = []
    pending_reservations: list[tuple[int, str, str, str, list[tuple[int, str, int]]]] = []
    plugin_rules = []
    unreadable_plugins = False
    if origin == "chat":
        from rivia_own_plugins import PluginError, _hard_check
        from rivia_plugins import in_use

        try:
            plugin_rules = [{**item, "scope": {"plugin": plugin["name"]}} for plugin in in_use()
                            for item in plugin["items"] if item["type"] == "rule"]
            # A damaged check must not quietly stop applying.
            for rule in plugin_rules:
                if rule["kind"] == "hard":
                    rule["check"] = _hard_check(rule["check"], cmap)
                elif rule["kind"] != "soft":
                    raise PluginError("Unknown plugin rule.")
        except (PluginError, KeyError, TypeError):
            plugin_rules = []
            unreadable_plugins = True

    def _hard_rules(connector: str) -> list[dict]:
        if connector not in hard_cache:
            hard_cache[connector] = [r for r in list_rules(connector, active_only=True) if r["kind"] == "hard"]
        return hard_cache[connector]

    for idx, step in enumerate(steps):
        if not isinstance(step, dict):
            blocked.append({"step": idx, **_owner_fields(None), "rule_id": None, "rule": "", "why": "unknown tool"})
            continue

        tool_name = step.get("tool")
        owner = _tool_owner(tool_name, cmap)
        if owner is None:
            blocked.append({"step": idx, **_owner_fields(None), "rule_id": None, "rule": "", "why": "unknown tool"})
            continue

        connector, _kind = owner
        if connector not in touched_connectors:
            touched_connectors.append(connector)

        raw_args = step.get("args")
        if raw_args is None:
            args = {}
        elif isinstance(raw_args, dict):
            args = raw_args
        else:
            blocked.append({"step": idx, **_owner_fields(connector), "rule_id": None, "rule": "", "why": "args must be an object"})
            continue

        when_val = step.get("when")
        if when_val is None or when_val == "":
            step_ts = base_ts
        else:
            try:
                step_ts = float(rtime.to_epoch(when_val, name="when"))
            except rtime.RiviaError:
                blocked.append({"step": idx, **_owner_fields(connector), "rule_id": None, "rule": "", "why": "invalid time in when"})
                continue

        # check_my_plan and search_rules are never blocked.
        if tool_name in NEVER_BLOCKED_TOOLS:
            continue

        if unreadable_plugins:
            ask = {"step": idx, **_owner_fields(connector), "rule_id": None,
                   "rule": "The plugin's rules couldn't be read. Ask first."}
            if connector != "rivia" and _kind == "acts":
                needs_confirm.append(ask)
            else:
                blocked.append({**ask, "why": "plugin rules unavailable"})
                continue
        hard_rules = _hard_rules(connector) + [rule for rule in plugin_rules if rule["kind"] == "hard"]
        if not hard_rules:
            continue

        day = rtime.day_key(step_ts)
        cur_min = rtime.minutes_of_day(step_ts)
        step_blocked = False
        step_max_rules: list[tuple[int, str, int]] = []

        for rule in hard_rules:
            rid = rule["id"]
            rtext = rule["text"]
            chk = rule["check"]
            if not isinstance(chk, dict) or chk.get("type") not in CHECK_TYPES:
                blocked.append({
                    "step": idx,
                    **_owner_fields(connector),
                    "rule_id": rid,
                    "rule": rtext,
                    "why": "invalid rule check",
                })
                step_blocked = True
                continue

            ctype = chk["type"]
            if ctype == "forbid_tool":
                if chk.get("tool") == tool_name:
                    blocked.append({
                        "step": idx,
                        **_owner_fields(connector),
                        "rule_id": rid,
                        "rule": rtext,
                        "why": "tool %s is forbidden" % tool_name,
                    })
                    step_blocked = True

            elif ctype == "quiet_hours":
                tools_list = chk.get("tools") or []
                applies = (len(tools_list) == 0) or (tool_name in tools_list)
                if applies and _in_quiet_hours(cur_min, chk["start"], chk["end"]):
                    blocked.append({
                        "step": idx,
                        **_owner_fields(connector),
                        "rule_id": rid,
                        "rule": rtext,
                        "why": "quiet hours (%s-%s ET)" % (chk["start"], chk["end"]),
                    })
                    step_blocked = True

            elif ctype == "max_per_day":
                # A queued Confirm card consumed its slot when the tool was requested.
                if already_counted and not count:
                    continue
                if chk.get("tool") == tool_name:
                    limit_n = int(chk["n"])
                    step_max_rules.append((rid, rtext, limit_n))
                    ckey = (connector, day, tool_name)
                    if ckey not in sim_counts:
                        sim_counts[ckey] = _read_day_count(connector, day, tool_name)
                    used = sim_counts[ckey]
                    if used >= limit_n:
                        blocked.append({
                            "step": idx,
                            **_owner_fields(connector),
                            "rule_id": rid,
                            "rule": rtext,
                            "why": "daily limit reached (%d/%d today)" % (used, limit_n),
                        })
                        step_blocked = True

            elif ctype == "needs_confirm":
                if chk.get("tool") == tool_name:
                    needs_confirm.append({
                        "step": idx,
                        **_owner_fields(connector),
                        "rule_id": rid,
                        "rule": rtext,
                    })

            elif ctype == "forbid_arg":
                if chk.get("tool") == tool_name and _forbid_arg_matches(chk, args):
                    blocked.append({
                        "step": idx,
                        **_owner_fields(connector),
                        "rule_id": rid,
                        "rule": rtext,
                        "why": "argument %s is forbidden" % chk["arg"],
                    })
                    step_blocked = True

            elif ctype == "only_when_asked":
                if chk.get("tool") == tool_name and origin != "chat":
                    blocked.append({
                        "step": idx,
                        **_owner_fields(connector),
                        "rule_id": rid,
                        "rule": rtext,
                        "why": "only allowed when Jordan asks",
                    })
                    step_blocked = True

        if not step_blocked and step_max_rules:
            ckey = (connector, day, tool_name)
            sim_counts[ckey] = sim_counts.get(ckey, 0) + 1
            if count:
                pending_reservations.append((idx, connector, day, tool_name, step_max_rules))

    # Atomically commit daily call counts only when count=True and all steps passed.
    if count and not blocked and pending_reservations:
        for idx, connector, day, tool_name, max_rules in pending_reservations:
            hit = _reserve_day_count(connector, day, tool_name, max_rules)
            if hit is not None:
                rid, rtext, limit_n = hit
                blocked.append({
                    "step": idx,
                    **_owner_fields(connector),
                    "rule_id": rid,
                    "rule": rtext,
                    "why": "daily limit reached (%d/%d today)" % (limit_n, limit_n),
                })

    # The proactive speech gate uses hard checks only. Never embed or rank soft rules here.
    reminders = [] if origin == "proactive" else _soft_reminders(
        touched_connectors,
        _step_query_text(steps),
        limit=MAX_REMINDERS,
        allow_subprocess_embed=(not count),
    )
    if origin != "proactive":
        reminders.extend({**_owner_fields(None), **rule["scope"], "rule_id": rule["id"], "rule": rule["text"]}
                         for rule in plugin_rules if rule["kind"] == "soft")

    return {
        "allowed": len(blocked) == 0,
        "blocked": blocked,
        "reminders": reminders,
        "needs_confirm": needs_confirm,
    }
