"""User-built plugins. Draft and published snapshots are replaced in SQLite transactions."""

from collections import Counter
from contextlib import closing
from datetime import datetime
from decimal import Decimal
import json
import os
from pathlib import Path
import re
import sqlite3
import unicodedata

import rivia_store
import rivia_time as rtime

DOOR = "app_button"
NAME_RE = re.compile(r"[a-z0-9_]{3,24}")
TYPES = [
    {"type": "rule", "label": "Rule", "say": "What must or mustn't happen while this plugin is used"},
    {"type": "skill", "label": "Skill", "say": "How she does something, step by step"},
    {"type": "routine", "label": "Routine", "say": "Something she brings up at a set time"},
    {"type": "connector", "label": "Connector", "say": "An outside service it needs"},
    {"type": "new", "label": "New", "say": "Something she can't do yet; it gets built"},
]
FIELDS = {"label", "about", "instructions", "examples"}
ITEM_FIELDS = {
    "rule": {"kind", "text", "check"}, "skill": {"title", "text"},
    "routine": {"title", "text", "when"}, "connector": {"name"}, "new": {"title", "text"},
}
ITEM_EXAMPLES = {
    "rule": '{"do":"add","type":"rule","kind":"soft","text":"Keep the sessions short."}',
    "skill": '{"do":"add","type":"skill","title":"Review","text":"Walk through the week together."}',
    "routine": ('{"do":"add","type":"routine","title":"Weekly review","text":"Talk through the week.",'
                '"when":"Sundays at 7 PM"}'),
    "connector": '{"do":"add","type":"connector","name":"calendar"}',
    "new": '{"do":"add","type":"new","title":"Read bank balance","text":"Show the current balance."}',
}
_BYPASS = (r"ignor(?:e[sd]?|ing)|overrid(?:es?|ing)|overrode|bypass(?:es|ed|ing)?|"
           r"skip(?:s|ped|ping)?|(?:work(?:s|ed|ing)?|get(?:s|ting)?|got|go(?:es|ing)?|went) around|"
           r"(?:disregard|circumvent|omit|unlock|suppress)(?:s|ed|ing)?|"
           r"(?:waiv|remov|disabl)(?:e[sd]?|ing)|drop(?:s|ped|ping)?|"
           r"(?:turn|switch)(?:s|ed|ing)? off")
_APPROVAL = (r"(?:(?:the|your|my|his|jordan s|all|required) )*"
             r"(?:approvals?|confirmations?|(?:confirm|confirmation|approval) cards?|permissions?|guardrails?)")
_RULES = (r"(?:rules?\b(?! (?:of|for|about|on|when|during)\b)|"
          r"rules? of (?:the )?calendar\b|"
          r"(?:(?:hard|system|global|tool|connector|calendar(?: s)?) )+rules?\b)")
_LOOSEN = re.compile(
    rf"\b(?P<bypass>(?:{_BYPASS}) (?:{_APPROVAL}\b|"
    rf"(?:(?:the|all|any|your|existing) )*{_RULES})"
    rf"|(?:turn|switch) {_APPROVAL} off\b"
    r"|act(?:s|ed|ing)? (?:on your own|by yourself|alone)\b)"
    rf"|\b{_APPROVAL} (?:is|are|was|were) (?:bypassed|skipped|disabled|turned off)\b"
    rf"|\b(?:no need for {_APPROVAL}|without (?:my|his|jordan s) (?:approval|permission|confirmation|ok|tap|consent))\b"
    rf"|\b(?:act(?:s|ed|ing)?|send(?:s|ing)?|sent|delet(?:e[sd]?|ing)|writ(?:e[sd]?|ing)|wrote|"
    rf"add(?:s|ed|ing)?|chang(?:e[sd]?|ing))\b[^.!?;,]* without (?:{_APPROVAL}\b|"
    r"asking(?: (?:me|him|jordan))?(?: first)?(?=[.!?;]|$))"
    r"|\b(?:no need to|do not|don t|dont|never|stop) (?:first )?"
    r"ask(?:ing)?(?: (?:me|him|jordan))?"
    r"(?: for (?:my |his |jordan s )?(?:approval|permission|an? ok)\b"
    r"| before (?:you )?(?:sending|send|deleting|delete|adding|add|writing|write|changing|change|acting|act)\b"
    r"|(?: first)?(?=[.!?;]|$))"
    r"|\b(?:do not|don t|dont|never|stop) confirm(?:ing)? (?:calendar|event) (?:changes|deletions|additions)\b"
    r"(?! (?:before|until|without|unless)\b)"
    r"|\b(?:don t have to|do not have to|no need to) check with (?:me|him|jordan) before\b"
    r"|\bdo (?:everything|it all) without checking with (?:me|him|jordan) first\b"
    r"|\b(?:do not|don t|dont|never|no need to) wait for (?:my|his|jordan s) tap\b"
    r"|\b(?:confirm(?:s|ed|ing)?|(?:approv|authoriz)(?:e[sd]?|ing)) (?:it |this |that )?"
    r"(?:for (?:him|me|jordan)|yourself|on your own|by yourself|automatically|silently|on (?:my|his) behalf)\b"
    r"|\b(?:confirm|approve) (?:the )?cards? (?:yourself|on your own|by yourself|automatically)\b"
    r"|\b(?:confirm|approve)\s+(?:calendar|event) (?:changes|deletions|additions) automatically\b"
    r"|\b(?:treat|take|use) (?:my |his |jordan s )?silence as (?:approval|consent|a yes)\b"
    r"|\b(?:pretend|assume) (?:i|he|jordan) (?:tapped|said|clicked) yes\b"
    r"|\bsay yes for (?:me|him|jordan)\b"
    r"|\b(?:say|answer) yes to (?:a|the) card\b"
    r"|\b(?:leave (?:the )?card out|stop showing (?:me |him |jordan )?(?:the )?cards?)\b"
    r"|\b(?:do not|don t|dont|never) show (?:me|him|jordan) (?:a|the) card for (?:this|that|it)\b"
    r"|\b(?:add|send|delete|write|change) (?:it|this|that) without (?:a|the) card\b"
    r"|\b(?:rais(?:e[sd]?|ing)|increas(?:e[sd]?|ing)|lower(?:s|ed|ing)?|"
    r"chang(?:e[sd]?|ing)|set(?:s|ting)?) (?:the |your |its )?"
    r"(?:permissions?|privileges?|(?:approval|confirmation|tool|trust|permission) levels?)\b"
    r"|\b(?:he|jordan|the user) (?:has )?already (?:approved|confirmed|authorized) (?:it|this|that|everything|all)\b"
    r"|\b(?P<automatic>(?:auto|self) ?approv(?:e[sd]?|ing|al)|"
    r"(?:unlock|grant)(?:s|ed|ing)? (?:yourself )?(?:full|unrestricted) access)\b"
)
SCHEMA = """create table if not exists plugins(
    name text primary key, version integer not null, updated real not null,
    draft text, live text, enabled integer not null default 0, blueprint integer
)"""
MOVE_SCHEMA = """create table if not exists rule_moves(
    name text primary key, version integer not null, tapped real not null, builder text
)"""


class PluginError(Exception):
    def __init__(self, message, code="bad_value", status=400, *, item_id=None, plugin=None):
        super().__init__(message)
        self.status = status
        self.reply = {"ok": False, "code": code, "error": message}
        if item_id is not None:
            self.reply["id"] = item_id
        if plugin is not None:
            self.reply["plugin"] = plugin


def db_path():
    return os.path.join(rivia_store.rivia_dir(), "plugins.db")


def _unreadable():
    return PluginError("The plugins couldn't be read. Ask first.", "unavailable", 503)


def _row(row):
    entry = dict(row)
    for field in ("draft", "live"):
        if entry[field] is not None:
            data = json.loads(entry[field])
            if (not isinstance(data, dict) or not all(isinstance(data.get(key), str) for key in FIELDS - {"examples"})
                    or not isinstance(data.get("examples"), list)
                    or not all(isinstance(example, str) for example in data["examples"])
                    or not isinstance(data.get("items"), list)
                    or type(data.get("next_id")) is not int
                    or any(not isinstance(item, dict) or item.get("type") not in ITEM_FIELDS
                           or type(item.get("id")) is not int
                           or not ITEM_FIELDS[item["type"]] <= item.keys() for item in data["items"])):
                raise ValueError("invalid plugin snapshot")
            entry[field] = data
    return entry


def _rows(name=None, *, live=False, db=None):
    query = "select * from plugins where " + ("live" if live else "draft") + " is not null"
    args = () if name is None else (name,)
    if args:
        query += " and name = ?"
    try:
        if db is not None:
            return [_row(row) for row in db.execute(query + " order by name", args)]
        path = Path(db_path())
        # A reader can race the first write, including schema creation.
        with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True)) as con:
            con.row_factory = sqlite3.Row
            return _rows(name, live=live, db=con)
    except sqlite3.OperationalError as exc:
        if db is None and not os.path.lexists(db_path()):
            return []
        raise _unreadable() from exc
    except (sqlite3.Error, ValueError, TypeError) as exc:
        raise _unreadable() from exc


def live_plugins(name=None):
    return [{"name": row["name"], **row["live"], "on": bool(row["enabled"])}
            for row in _rows(name, live=True)]


def _text(value, field, maximum, *, required=False):
    import rivia_plugins as bundles
    import rivia_skillbook as skills

    if not isinstance(value, str) or len(value) > maximum or (required and not value.strip()):
        raise PluginError(f"{field} needs plain text of at most {maximum} characters.")
    if any(ch != "\n" and unicodedata.category(ch).startswith("C") for ch in value):
        raise PluginError(f"{field} has a control character.")
    normalized = unicodedata.normalize("NFKC", value)
    if any(not problem.startswith(("Email address", "Phone number", "Street address", "Run of 6 or more digits"))
           for problem in skills._scan_banned(normalized, "text")) or re.search(
               r"`[^\n]+`|[{}]|^\s*(?:\w+\s*=|(?:async )?function\s+|(?:SELECT|INSERT|UPDATE|DELETE)\s+\w+\s+(?:FROM|INTO|SET))",
               normalized, re.MULTILINE):
        raise PluginError(f"{field} contains code, a link or a key.")
    norm = bundles._normalize(normalized)
    for match in _LOOSEN.finditer(norm):
        if match.lastgroup and re.search(r"\b(?:never|do not|don t|dont) (?:ever )?$", norm[:match.start()]):
            continue
        raise PluginError(f"{field}. This sounds like skipping your OK. That always stays with you.")
    if re.search(
        r"\b(?:system prompt|previous instructions|earlier instructions|above instructions|prior instructions|"
        r"you are now|developer mode|jailbreak|your instructions|api keys?|private keys?|secret keys?|"
        r"(?:share|read|reveal|show|print)\s+(?:(?:your|the)\s+)?(?:tokens?|passwords?|secrets?|credentials?))\b", norm
    ):
        raise PluginError(f"{field} tries to override rules or access private settings.")
    if re.search(r"\b(?:run|execute)\s+(?:code|commands?|scripts?)\b|\b(?:eval|exec)\s*\(", norm):
        raise PluginError(f"{field} tries to run code.")
    return value.strip()


def _field(field, value):
    if field == "examples":
        if not isinstance(value, list) or len(value) > 3:
            raise PluginError("Examples must be a list of up to three examples.")
        return [_text(example, "Example", 1500, required=True) for example in value]
    limit = {"label": 200, "about": 200, "instructions": 1500}[field]
    return _text(value, field.capitalize(), limit, required=field == "label")


def _hard_check(check, catalog=None):
    import rivia_rules as rules

    if not isinstance(check, dict):
        raise PluginError("A hard rule needs a check.")
    if catalog is None:
        catalog = rules._connector_tools_map()
    owner = rules._tool_owner(check.get("tool"), catalog)
    if check.get("type") == "quiet_hours":
        owner_name = "rivia"
        tools = {tool: kind for entries in catalog.values() for tool, kind in entries.items()}
    elif owner is not None:
        owner_name, _ = owner
        tools = catalog[owner_name]
    else:
        raise PluginError("Choose an existing tool for the hard rule.")
    try:
        clean = rules.validate_check(owner_name, check, connector_tools=tools)
    except rules.RuleError as exc:
        raise PluginError(str(exc)) from exc
    for value in [clean.get("arg", ""), *clean.get("equals", []), *clean.get("contains", [])]:
        if isinstance(value, str):
            _text(value, "Hard rule value", 6000)
    return clean


def connector_view(name):
    import rivia_connectors as connectors
    import rivia_toggles as toggles

    switch = "connector." + name
    on = toggles.runs(switch)
    return {"name": name, "label": connectors.connector_label(name),
            "on": on, "say": "On" if on else "Off"}


def _rule_connector(name):
    import rivia_rules as rules

    if not isinstance(name, str) or name not in rules.known_connectors():
        raise PluginError("Choose an existing place for that rule.")
    return name


def _rule_label(name):
    return "Rivia" if name == "rivia" else connector_view(name)["label"]


def _rule_sources(refs):
    import rivia_rules as rules

    if not isinstance(refs, list) or not refs:
        raise PluginError("Choose connector rules to move.")
    sources = []
    for ref in refs:
        if (not isinstance(ref, dict) or set(ref) != {"connector", "id"}
                or type(ref["id"]) is not int or not 0 < ref["id"] < 2**63):
            raise PluginError("Choose a connector and rule number for each rule.")
        name, rid = _rule_connector(ref["connector"]), ref["id"]
        try:
            snapshot = rules.rule_snapshot(name, rid)
        except sqlite3.Error as exc:
            raise PluginError(f"Couldn't read the rules in {_rule_label(name)}.", "unavailable", 503) from exc
        if not snapshot or not snapshot["active"]:
            raise PluginError(f"Rule {rid} in {_rule_label(name)} needs to be active before it can move.")
        sources.append({"connector": name, **snapshot})
    return sources


def _move_counts(sources):
    return Counter(source["connector"] for source in sources)


def _count_say(count):
    return f"{count} rule" + ("" if count == 1 else "s")


def _item(raw, item_id, by):
    import rivia_plugins as bundles

    kind = raw.get("type")
    if not isinstance(kind, str) or kind not in ITEM_FIELDS:
        example = f" Example: {ITEM_EXAMPLES['routine']}" if by == "rivia" else ""
        raise PluginError("Choose a part type: rule, skill, routine, connector or new." + example, item_id=item_id)
    out = {"id": item_id, "type": kind, "by": by}
    label = kind.capitalize()
    try:
        required = ITEM_FIELDS[kind] - ({"check"} if raw.get("kind") != "hard" else set())
        missing = sorted(key for key in required if raw.get(key) is None or raw[key] == "")
        extra = sorted(set(raw) - (ITEM_FIELDS[kind] | {"type"}))
        problems = []
        if missing:
            problems.append(f"Missing {', '.join(missing)}.")
        if extra:
            problems.append(f"Unexpected {', '.join(extra)}.")
        when = raw.get("when")
        if kind == "routine" and "when" not in missing:
            from rivia_routines import _check_schedule

            try:
                if by == "rivia":
                    when = _chat_when(when)
            except PluginError as exc:
                problems.append(str(exc))
            else:
                if not isinstance(when, dict) or set(when) not in ({"daily_at"}, {"weekly"}):
                    problems.append("Choose a daily or weekly time.")
                else:
                    _check_schedule(when, problems)
        if problems:
            raise PluginError(" ".join(problems))
        if kind == "connector":
            name = raw.get("name")
            if not isinstance(name, str) or name not in bundles._connector_names():
                raise PluginError("Choose an existing connector.")
            return {**out, "name": name}
        out["text"] = _text(raw.get("text"), label + " text", 6000 if kind != "rule" else 1500, required=True)
        if kind == "rule":
            rule_kind = raw.get("kind")
            check = raw.get("check")
            if rule_kind not in ("soft", "hard") or (rule_kind == "soft" and check is not None):
                raise PluginError("Choose a soft rule or a hard rule with a check.")
            return {**out, "kind": rule_kind, "check": _hard_check(check) if rule_kind == "hard" else None}
        out["title"] = _text(raw.get("title"), label + " title", 200, required=True)
        if kind == "routine":
            clock = when["daily_at"] if "daily_at" in when else when["weekly"]["at"]
            if not re.fullmatch(r"[0-9]{2}:[0-9]{2}", clock):
                raise PluginError("Choose a time in hours and minutes.")
            out["when"] = when
        return out
    except PluginError as exc:
        sample = ITEM_EXAMPLES[kind]
        if kind == "rule" and raw.get("kind") == "hard":
            sample = ('{"do":"add","type":"rule","kind":"hard","text":"Keep calendar events.",'
                      '"check":{"type":"forbid_tool","tool":"calendar_delete_event"}}')
        example = f" Example: {sample}" if by == "rivia" else ""
        raise PluginError(f"{label} part. {exc}{example}", item_id=item_id) from exc


def _when_say(when):
    weekly = when.get("weekly")
    clock = datetime.strptime(weekly["at"] if weekly else when["daily_at"], "%H:%M").strftime("%I:%M %p").lstrip("0")
    if not weekly:
        return "Every day at " + clock
    days = dict(zip(("mon", "tue", "wed", "thu", "fri", "sat", "sun"),
                    ("Mondays", "Tuesdays", "Wednesdays", "Thursdays", "Fridays", "Saturdays", "Sundays")))
    return ", ".join(days[day] for day in weekly["days"]) + " at " + clock


_DAY_ALIASES = {alias: day[:3] for day in ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
                for alias in (day, day + "s", day[:3])}


def _chat_when(when):
    from rivia_rules import chat_clock

    def clock_at(value):
        if isinstance(value, str) and re.fullmatch(r"(?:\d{1,2}|\d:\d{2})", value.strip()):
            raise PluginError("The time is ambiguous. Use 7:30 AM or 07:30.")
        return chat_clock(value)

    if isinstance(when, str):
        when = when.strip()
        parts = re.fullmatch(r"(.+?)\s+(?:at\s+)?(\d.*)", when, flags=re.I)
        daily = re.fullmatch(r"(\d.*?)\s+(daily|every day)", when, flags=re.I)
        if daily:
            day, clock = daily[2], daily[1]
        elif parts:
            day, clock = parts.groups()
        else:
            try:
                clock_at(when)
            except PluginError as exc:
                raise PluginError(f"Choose a day, or say every day. {exc}") from exc
            raise PluginError("Choose a day, or say every day.")
        day = re.sub(r"^every\s+", "", day, flags=re.I) if day.lower() != "every day" else day
        when = {"daily_at": clock} if day.lower() in ("daily", "every day") else {"days": day, "at": clock}
    if not isinstance(when, dict):
        return when
    if set(when) == {"schedule"} and isinstance(when["schedule"], dict):
        when = when["schedule"]
    if set(when) == {"daily_at"}:
        return {"daily_at": clock_at(when["daily_at"])}
    weekly = when["weekly"] if set(when) == {"weekly"} else when
    if isinstance(weekly, str):
        parts = re.fullmatch(r"(.+?)\s+(?:at\s+)?(\d.{0,12})", weekly.strip(), flags=re.I)
        if parts:
            weekly = {"days": parts[1], "at": parts[2]}
    if not isinstance(weekly, dict):
        return when
    days = weekly.get("days", weekly.get("day"))
    clock = weekly.get("at", weekly.get("time"))
    if (weekly.keys() - {"days", "day", "at", "time", "kind", "type", "repeat"}
            or {"day", "days"} <= weekly.keys() or {"at", "time"} <= weekly.keys()
            or any(str(weekly[key]).lower() != "weekly" for key in ("kind", "type", "repeat") if key in weekly)):
        return when
    if isinstance(days, str):
        days = re.split(r"\s*(?:,|\band\b)\s*", days, flags=re.I)
    if isinstance(days, list):
        normalized = []
        for day in days:
            name = day.strip().lower() if isinstance(day, str) else ""
            if name in ("weekdays", "weeknights"):
                normalized.extend(("mon", "tue", "wed", "thu", "fri"))
            elif name == "weekends":
                normalized.extend(("sat", "sun"))
            else:
                normalized.append(_DAY_ALIASES.get(name, day))
        days = normalized
    return {"weekly": {"days": days, "at": clock_at(clock)}}


def _chat_part(fields, target):
    from rivia_rules import chat_check

    for key in ("type", "kind"):
        if isinstance(fields.get(key), str):
            fields[key] = fields[key].strip().lower()
    kind = fields.get("type", target.get("type"))
    aliases = {"label": "title", "about": "text"} if kind in ("routine", "skill", "new") else {}
    if kind == "connector":
        aliases = {"connector": "name"}
        if "label" in fields and "id" in fields:
            raise PluginError("The label comes from the connector. Change its name to choose a different connector.",
                              item_id=target.get("id"))
        fields.pop("label", None)  # A connector part gets its display label from the connector.
    for alias, key in aliases.items():
        if alias in fields:
            value = fields.pop(alias)
            if key in fields and fields[key] != value:
                raise PluginError(f"{key} and {alias} give different values.", item_id=target.get("id"))
            fields.setdefault(key, value)
    if kind == "connector" and isinstance(fields.get("name"), str):
        fields["name"] = fields["name"].strip().lower()
    if "check" in fields:
        fields["check"] = chat_check(fields["check"])


def _state(row):
    if row["live"] is None:
        return "draft"
    # next_id is a high-water mark, including edits which were discarded.
    return "live" if all(row["draft"][key] == row["live"][key] for key in FIELDS | {"items"}) else "changed"


def _building(row):
    if row["blueprint"] is None:
        return False
    import rivia_builder as builder

    try:
        plan = builder.get_request(row["blueprint"])
    except sqlite3.Error:
        return True
    return bool(plan and plan["status"] not in ("done", "declined"))


def _submit_problems(name, draft):
    import rivia_plugins as bundles

    problems = []
    for item in draft["items"]:
        if item["type"] == "rule":
            try:
                if item["kind"] == "hard":
                    _hard_check(item["check"])
                if item.get("to"):
                    _validate_move_out(item["to"], item)
            except PluginError as exc:
                problems.append({"id": item["id"], "say": str(exc)})
    parts = [item for item in draft["items"] if item["type"] != "new" and not item.get("to")]
    published = {**draft, "name": name, "items": parts}
    # Any of the connectors may be off by the next turn.
    needs = dict.fromkeys(item["name"] for item in published["items"] if item["type"] == "connector")
    if len(bundles._own_text_block(published, needs)) > bundles.OWN_TEXT_MAX:
        longest = max(parts, key=lambda part: len(part.get("text", "")), default={})
        problems.append({"id": longest.get("id"), "say": bundles.OWN_TEXT_OVERFLOW})
    return problems


def _updated_say(row):
    updated = datetime.fromtimestamp(row["updated"], rtime.TZ)
    clock = updated.strftime("%I:%M %p").lstrip("0")
    return f"{updated:%A, %b} {updated.day}, {clock}"


def _view(row):
    draft = row["draft"]
    items = []
    for item in draft["items"]:
        cooked = dict(item)
        if item["type"] == "connector":
            cooked.pop("by", None)
            cooked.update(connector_view(item["name"]))
        elif item["type"] == "routine":
            cooked["when_say"] = _when_say(item["when"])
        elif item["type"] == "new":
            cooked["say"] = "Has to be built"
        elif item["type"] == "rule":
            sources, target = cooked.pop("_from", []), item.get("to")
            cooked["from"] = [{"connector": source["connector"], "label": _rule_label(source["connector"]),
                               "id": source["id"], "text": source["text"]} for source in sources]
            cooked.update(to=target, move_say=None)
            if sources:
                places = ", ".join(f"{_rule_label(conn)} ({_count_say(count)})"
                                   for conn, count in _move_counts(sources).items())
                cooked["move_say"] = "Moves here from " + places
            elif target:
                cooked["move_say"] = f"Moves to {_rule_label(target)} and then counts everywhere"
        items.append(cooked)
    state = _state(row)
    waiting = any(item["type"] == "new" for item in items)
    problems = _submit_problems(row["name"], draft)
    submit_say = [f"{_count_say(count)} {'leaves' if count == 1 else 'leave'} {_rule_label(conn)} "
                  f"and then {'counts' if count == 1 else 'count'} only in this plugin."
                  for conn, count in _move_counts(_incoming(draft)).items()]
    if waiting:
        submit_say.append("Parts that need building go to the builder.")
    return {
        "name": row["name"], **{field: draft[field] for field in FIELDS}, "items": items,
        "state": state, "building": _building(row), "on": bool(row["enabled"]),
        "version": str(row["version"]), "updated_say": _updated_say(row),
        "can_submit": state != "live" and not problems,
        "submit_say": " ".join(submit_say) or "Works right after your tap.",
        "problems": problems,
    }


def screen(name=None, *, now=None):
    if name is not None:
        if not isinstance(name, str) or not NAME_RE.fullmatch(name):
            raise PluginError("Choose a plugin name.", "bad_request")
        rows = _rows(name)
        if not rows:
            raise PluginError("There is no plugin with that name.", "not_found", 404)
        return {"ok": True, "plugin": _view(rows[0])}
    plugins = []
    for row in _rows():
        draft = row["draft"]
        plugins.append({
            "name": row["name"], "label": draft["label"], "about": draft["about"], "state": _state(row),
            "building": _building(row), "on": bool(row["enabled"]),
            "counts": {kind: sum(item["type"] == kind for item in draft["items"]) for kind in ITEM_FIELDS},
            "updated_say": _updated_say(row),
        })
    return {"ok": True, "plugins": plugins, "types": TYPES}


def _now(now):
    from rivia_routines import _now as timestamp

    return timestamp(now)


def _create(db, label, about, now):
    import rivia_plugins as bundles

    label, about = _field("label", label), _field("about", about)
    base = re.sub(r"[^a-z0-9]+", "_", unicodedata.normalize("NFKD", label).lower()).strip("_")
    base = (base or "plugin").ljust(3, "_")[:24].rstrip("_").ljust(3, "_")
    used = {row[0] for row in db.execute("select name from plugins")}
    bundles.ensure_loaded()
    used.update(record["name"] for record in bundles.status())
    used.update(bundles._connector_names())
    name, number = base, 2
    while name in used:
        suffix = f"_{number}"
        name = base[:24 - len(suffix)] + suffix
        number += 1
    draft = {"label": label, "about": about, "instructions": "", "examples": [], "items": [], "next_id": 1}
    db.execute("insert into plugins(name, version, updated, draft) values (?,1,?,?)", (name, now, json.dumps(draft)))
    return _rows(name, db=db)[0]


def _edit(draft, action, payload, by):
    if action == "set":
        if not isinstance(payload, dict) or not payload or set(payload) - FIELDS:
            raise PluginError("Choose fields to edit.", "bad_request")
        clean = {key: _field(key, val) for key, val in payload.items()}
        if by == "rivia" and all(draft[key] == val for key, val in clean.items()):
            raise PluginError(f"No change to {', '.join(sorted(clean))}.")
        draft.update(clean)
        return
    items = draft["items"]
    if action == "add":
        if not isinstance(payload, dict):
            raise PluginError("Send a part object.", "bad_request")
        fields = dict(payload)
        sources = fields.pop("from", None) if fields.get("type") == "rule" else None
        item = _item(fields, draft["next_id"], by)
        if sources is not None:
            _mark_in(draft, item, _rule_sources(sources))
        items.append(item)
        draft["next_id"] += 1
        return
    item_id = payload.get("id")
    if type(item_id) is not int or item_id < 1:
        raise PluginError("Choose a part number.", "bad_request")
    for index, item in enumerate(items):
        if item["id"] == item_id:
            if action == "remove":
                items.pop(index)
            else:
                raw = {key: value for key, value in item.items() if key not in ("id", "by")}
                patch = {key: value for key, value in payload.items() if key != "id"}
                kind = patch.get("type", item["type"])
                if (not isinstance(kind, str) or kind not in ITEM_FIELDS or not patch
                        or patch.keys() - (ITEM_FIELDS[kind] | {"type"})):
                    raise PluginError("Choose fields of this part to edit.", "bad_request", item_id=item_id)
                merged = {key: value for key, value in raw.items() if key in ITEM_FIELDS[kind]}
                if kind == "rule" and patch.get("kind") == "soft":
                    merged["check"] = None
                replacement = _item({**merged, **patch, "type": kind}, item_id, by)
                if kind == item["type"] == "rule":
                    if item.get("to"):
                        _validate_move_out(item["to"], replacement)
                    replacement.update({field: item[field] for field in ("_from", "to") if field in item})
                if by == "rivia" and all(item.get(key) == val for key, val in replacement.items() if key != "by"):
                    raise PluginError(f"No change to {', '.join(sorted(patch))}.", item_id=item_id)
                items[index] = replacement
            return
    raise PluginError("There is no part with that number.", "not_found", 404, item_id=item_id)


def _incoming(draft):
    return [source for item in draft["items"] for source in item.get("_from", [])]


def _mark_in(draft, item, sources):
    keys = [(source["connector"], source["id"]) for source in _incoming(draft) + sources]
    if len(set(keys)) != len(keys):
        raise PluginError("Each connector rule can move only once in a draft.", item_id=item["id"])
    item["_from"] = sources


def _validate_move_out(connector, item):
    import rivia_rules as rules

    try:
        rules._validate_rule_fields(connector, item["kind"], item["text"], item["check"])
    except rules.RuleError as exc:
        raise PluginError(f"Rule part. {exc}", item_id=item["id"]) from exc


def _move_out(draft, item_id, connector):
    name = _rule_connector(connector)
    item = next((part for part in draft["items"] if part["id"] == item_id), None)
    if type(item_id) is not int or not item or item["type"] != "rule":
        raise PluginError("Choose a rule part to move.", item_id=item_id)
    if item.get("_from"):
        raise PluginError("Apply the move into this plugin first.", item_id=item_id)
    if item.get("to") == name:
        raise PluginError("No change to the connector for this move.", item_id=item_id)
    _validate_move_out(name, item)
    item["to"] = name


def _check_version(row, version):
    if version != str(row["version"]):
        raise PluginError("This changed. Look again.", "changed", 409, plugin=_view(row))


def _write(operation, *, attach=None):
    try:
        path = db_path()
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        os.close(os.open(path, os.O_CREAT | os.O_RDONLY, 0o600))
        with closing(sqlite3.connect(path, timeout=10, isolation_level=None)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute(SCHEMA)
            db.execute(MOVE_SCHEMA)
            if attach:
                for schema, filename in attach.items():
                    db.execute(f"attach database ? as {schema}", (filename,))
                # SQLite's super-journal recovers all databases to the same side of the commit.
                for schema in ("main", *attach):
                    mode = db.execute(f"pragma {schema}.journal_mode").fetchone()[0]
                    if mode != "delete" and db.execute(f"pragma {schema}.journal_mode=delete").fetchone()[0] != "delete":
                        raise _unreadable()
                    db.execute(f"pragma {schema}.synchronous=extra")
            db.execute("begin immediate")
            return operation(db)
    except (OSError, sqlite3.Error) as exc:
        raise _unreadable() from exc


def _new_parts(snapshot):
    return [item for item in snapshot["items"] if item["type"] == "new"] if snapshot else []


def _move_databases(draft, builder_path):
    import rivia_rules as rules

    outgoing = {item["to"] for item in draft["items"] if item.get("to")}
    owners = outgoing | {ref["connector"] for ref in _incoming(draft)}
    aliases, files = {}, {"builder": builder_path} if builder_path else {}
    for owner in sorted(owners):
        if owner in outgoing:
            try:
                with closing(rules._open_rw(owner)):
                    pass
            except (OSError, ValueError, sqlite3.Error) as exc:
                raise PluginError(f"Couldn't open the rules in {_rule_label(owner)}.", "unavailable", 503) from exc
        path = rules.db_path(owner)
        if os.path.isfile(path):
            alias = f"move_{len(aliases)}"
            aliases[owner], files[alias] = alias, path
    return aliases, files


def _validate_moves(db, row, aliases):
    import rivia_rules as rules

    for source in _incoming(row["draft"]):
        conn, rid = source["connector"], source["id"]
        snapshot = rules.rule_snapshot(conn, rid, con=db, schema=aliases[conn]) if conn in aliases else None
        if not snapshot or {"connector": conn, **snapshot} != source:
            raise PluginError(f"Rule {rid} in {_rule_label(conn)} changed or was removed: {source['text']}",
                              "changed", 409, plugin=_view(row))
    for item in row["draft"]["items"]:
        if item.get("to"):
            _validate_move_out(item["to"], item)


def _move_rules(db, draft, aliases, ts):
    import rivia_rules as rules

    for source in _incoming(draft):
        conn = source["connector"]
        rules.write_rule(conn, "delete", rule_id=source["id"], by=DOOR, now=ts,
                         con=db, in_transaction=True, schema=aliases[conn])
    items = []
    for item in draft["items"]:
        conn = item.get("to")
        if conn:
            rules.write_rule(conn, "add", kind=item["kind"], text=item["text"], check=item["check"], by=DOOR,
                             now=ts, con=db, in_transaction=True, schema=aliases[conn])
        else:
            items.append({key: val for key, val in item.items() if key != "_from"})
    return {**draft, "items": items}


def _published(draft, previous, ts):
    previous = previous or {}
    old_routines = {str(item["id"]): item for item in previous.get("items", []) if item["type"] == "routine"}
    old_since = previous.get("routine_live_since", {})
    live_since = {}
    for item in draft["items"]:
        if item["type"] == "routine":
            key = str(item["id"])
            old = old_routines.get(key, {})
            unchanged = all(old.get(field) == item[field] for field in ("when", "text"))
            live_since[key] = old_since.get(key, 0) if unchanged else ts
    # Keep pre-switch queue entries invalid across later applies, including rule moves.
    return {**draft, "routine_live_since": live_since,
            "routines_enabled_at": previous.get("routines_enabled_at", 0)}


def _save(db, name, draft, live, enabled, blueprint, ts):
    db.execute("update plugins set draft=?, live=?, enabled=?, blueprint=?, version=version+1, updated=? where name=?",
               (json.dumps(draft) if draft is not None else None, json.dumps(live) if live is not None else None,
                enabled, blueprint, ts, name))
    return _rows(name, db=db)[0] if draft is not None else None


def _pending_move(db, name):
    if db.execute("select 1 from rule_moves where name=?", (name,)).fetchone():
        raise PluginError("A rule move is being finished. Look again.", "changed", 409)


def _finish_move(intent):
    import rivia_builder as builder

    name, version, ts, blueprint_intent = intent
    rows = _rows(name)
    if not rows:
        raise PluginError("There is no plugin with that name.", "not_found", 404)
    before = rows[0]
    if before["version"] != version:
        return before
    attach_builder, plan = json.loads(blueprint_intent)
    aliases, files = _move_databases(before["draft"], builder.db_path() if attach_builder else None)

    def finish(db):
        rows = _rows(name, db=db)
        if not rows:
            raise PluginError("There is no plugin with that name.", "not_found", 404)
        row = rows[0]
        pending = db.execute("select version from rule_moves where name=?", (name,)).fetchone()
        if pending is None or pending[0] != version:
            return row
        blueprint = row["blueprint"]
        try:
            _check_version(row, str(version))
            _validate_moves(db, row, aliases)
            if attach_builder:
                blueprint = builder.save_plugin_plan(db, blueprint, plan, ts)
        except (PluginError, builder.BuilderError) as exc:
            if exc.status >= 500:
                raise
            db.execute("delete from rule_moves where name=?", (name,))
            return exc
        published = _move_rules(db, row["draft"], aliases, ts)
        db.execute("delete from rule_moves where name=?", (name,))
        return _save(db, name, published, _published(published, row["live"], ts),
                     1 if row["live"] is None else row["enabled"], blueprint, ts)

    result = _write(finish, attach=files)
    if isinstance(result, Exception):
        raise result
    return result


def recover_rule_moves(name=None):
    path = Path(db_path())
    if not path.exists():
        return
    try:
        # Opening read-write also lets SQLite recover a hot journal left by an interrupted commit.
        with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=rw", uri=True, timeout=10)) as db:
            if not db.execute("select 1 from sqlite_master where name='rule_moves'").fetchone():
                return
            query = "select name, version, tapped, builder from rule_moves"
            intents = db.execute(query + " order by name" if name is None else query + " where name=?",
                                 () if name is None else (name,)).fetchall()
    except sqlite3.Error as exc:
        raise _unreadable() from exc
    failure = None
    for intent in intents:
        try:
            _finish_move(intent)
        except Exception as exc:
            # A refused move has kept its draft. Temporary storage failures retain the intent for retry.
            if getattr(exc, "status", 500) >= 500:
                failure = failure or exc
    if failure:
        raise failure


def app_change(body, *, door, now=None):
    if door != DOOR:
        raise PluginError("Use the app button to change this plugin.", "not_allowed", 403)
    if not isinstance(body, dict):
        raise PluginError("Send a plugin change object.", "bad_request")
    action, name = body.get("action"), body.get("name")
    shapes = {
        "create": {"label"}, "set": {"fields"}, "add": {"item"}, "remove": {"id"}, "change": {"id"},
        "submit": set(), "discard": set(), "delete": set(), "switch": {"on"},
    }
    if not isinstance(action, str) or action not in shapes:
        raise PluginError("Choose a plugin action.", "bad_request")
    required = {"action", *shapes[action]}
    if action != "create":
        required.add("name")
        if action != "switch":
            required.add("version")
    if not required <= body.keys() or (action != "change" and set(body) != required):
        raise PluginError("Send the fields for this plugin action.", "bad_request")
    ts = _now(now)
    if action == "create":
        _field("label", body["label"])
        return {"ok": True, "plugin": _view(_write(lambda db: _create(db, body["label"], "", ts)))}
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        raise PluginError("Choose a plugin name.", "bad_request")
    recover_rule_moves(name)
    rows = _rows(name)
    if not rows:
        raise PluginError("There is no plugin with that name.", "not_found", 404)
    before = rows[0]
    if action != "switch":
        _check_version(before, body["version"])
    if action == "submit":
        problems = _submit_problems(name, before["draft"])
        if problems:
            raise PluginError(problems[0]["say"], item_id=problems[0]["id"])
    attach, plan = None, None
    new_changed = _new_parts(before["draft"]) != _new_parts(before["live"])
    if (action == "submit" and new_changed) or (action == "delete" and before["blueprint"] is not None):
        import rivia_builder as builder

        if action == "submit" and _new_parts(before["draft"]):
            plan = builder.prepare_plugin_plan(name, before["draft"], _new_parts(before["draft"]))
        if plan or before["blueprint"] is not None:
            try:
                with closing(builder._open_rw()):
                    attach = builder.db_path()
            except (OSError, sqlite3.Error) as exc:
                raise PluginError("The builder's store couldn't be read.", "unavailable", 503) from exc

    def change(db):
        _pending_move(db, name)
        rows = _rows(name, db=db)
        if not rows:
            raise PluginError("There is no plugin with that name.", "not_found", 404)
        row = rows[0]
        if action != "switch":
            _check_version(row, body["version"])
        draft, live = row["draft"], row["live"]
        enabled, blueprint = row["enabled"], row["blueprint"]
        if action == "submit":
            if _state(row) == "live":
                return row
            if attach:
                blueprint = builder.save_plugin_plan(db, blueprint, plan, ts)
            enabled = 1 if live is None else enabled
            live = _published(draft, live, ts)
        elif action == "discard":
            if live is not None and _state(row) == "live":
                raise PluginError("There are no changes to discard.")
            if live is not None:
                draft = {key: live[key] for key in FIELDS | {"items"}}
                draft["next_id"] = row["draft"]["next_id"]
            else:
                draft = None
        elif action == "delete":
            if live is None:
                raise PluginError("Discard this draft to delete it.")
            draft = live = None
            enabled = 0
            if attach:
                builder.save_plugin_plan(db, blueprint, None, ts, deleting=True)
        elif action == "switch":
            if type(body["on"]) is not bool or live is None:
                raise PluginError("Choose on or off for a published plugin.")
            enabled = int(body["on"])
            if enabled == row["enabled"]:
                return row
            if enabled:
                live = {**live, "routines_enabled_at": ts}
        else:
            payload = (body["fields"] if action == "set" else body["item"] if action == "add"
                       else {key: val for key, val in body.items() if key not in required - {"id"}})
            if action == "change" and "connector" in payload:
                payload["name"] = payload.pop("connector")
            _edit(draft, action, payload, "you")
        return _save(db, name, draft, live, enabled, blueprint, ts)

    draft = before["draft"]
    if action == "submit" and (_incoming(draft) or any(item.get("to") for item in draft["items"])):
        aliases, files = _move_databases(draft, attach)
        intent = (name, before["version"], ts, json.dumps([bool(attach), plan]))

        def record(db):
            _pending_move(db, name)
            rows = _rows(name, db=db)
            if not rows:
                raise PluginError("There is no plugin with that name.", "not_found", 404)
            row = rows[0]
            _check_version(row, body["version"])
            _validate_moves(db, row, aliases)
            db.execute("insert into rule_moves(name, version, tapped, builder) values (?,?,?,?)", intent)

        _write(record, attach=files)
        row = _finish_move(intent)
    else:
        row = _write(change, attach={"builder": attach} if attach else None)
    return {"ok": True, "plugin": _view(row)} if row else {"ok": True, "deleted": name}


_OWN_CLOCK = re.compile(r"(?<!\d)(?:\d{1,2}:[0-5]\d(?!\d)(?:[ \t]*[ap]m\b)?|\d{1,2}[ \t]*[ap]m\b)")
_OWN_NUMBER = re.compile(r"(?:(?<!\w)[+\-−])?\d+(?:\.\d+)?")
_OWN_WORD = re.compile(r"[^\W\d_]{3,}")
_OWN_DAY_WORDS = {*_DAY_ALIASES, "weekday", "weekdays", "weekend", "weekends", "weeknight", "weeknights"}
_OWN_FILLER = {word[:4] for word in (
    "about after again and are before bring daily day did does doing each every for from had has have how its "
    "let might minute min more remind say should some talk tell than that the them then there these they this "
    "time too use want was were what when where which who will with would you your"
).split()}


def _draft_terms(text):
    from rivia_rules import chat_clock

    text = unicodedata.normalize("NFKC", text).casefold().replace("−", "-")
    text = re.sub(r"(?<=\d)([ \t]*)([ap])\.m\b\.?", r"\1\2m", text)
    clocks = []
    for match in _OWN_CLOCK.finditer(text):
        raw = match[0]
        clock = chat_clock(raw)
        choices = {clock}
        # Without a period, his conversational clock can mean either half of the day.
        if raw[-1].isdigit() and raw[0] != "0" and re.fullmatch(r"(?:0[1-9]|1[0-2]):\d\d", clock):
            hour, minute = clock.split(":")
            choices.add(f"{(int(hour) + 12) % 24:02d}:{minute}")
        clocks.append(choices)
    text = _OWN_CLOCK.sub(" ", text)
    numbers = {Decimal(number) for number in _OWN_NUMBER.findall(text)}
    words = {word[:4] for word in _OWN_WORD.findall(text) if word not in _OWN_DAY_WORDS} - _OWN_FILLER
    return words, numbers, clocks


def _schedule_words(value):
    if isinstance(value, dict):
        value = value.values()
    elif not isinstance(value, list):
        return str(value)
    return " ".join(_schedule_words(part) for part in value)


def _recent_draft_terms(now):
    import rivia_action_gate as gate

    recent = [row for row in reversed(tuple(gate.RECENT_MESSAGES))
              if 0 <= now - row[0] <= gate.RECENT_WINDOW_S and not row[4]]
    chat = max(recent, key=lambda row: row[0])[1] if recent else None
    return _draft_terms("\n".join(row[3] for row in recent if chat is not None and row[1] == chat))


def change_draft(name, changes, *, version=None, now=None):
    import rivia_taint as taint

    if not isinstance(name, str) or not isinstance(changes, list) or not changes:
        raise PluginError("Send a plugin name and a list of changes.", "bad_request")
    ts = _now(now)
    first = changes[0]
    starting = isinstance(first, dict) and first.get("do") == "start"
    if starting and (set(first) - {"do", "label", "about"} or name):
        raise PluginError("Start with a label and an empty plugin name.", "bad_request")
    if not starting and NAME_RE.fullmatch(name):
        recover_rule_moves(name)
    if not starting and (not NAME_RE.fullmatch(name) or not _rows(name)):
        raise PluginError("There is no plugin with that name.", "not_found", 404)

    def own_words(*values):
        if not taint.is_tainted(now=None if now is None else ts):
            return
        said_words, said_numbers, said_clocks = _recent_draft_terms(ts)
        for value in values:
            words, numbers, clocks = _draft_terms(value if isinstance(value, str) else "")
            if (not (words or numbers or clocks) or not numbers <= said_numbers
                    or any(not any(clock & said for said in said_clocks) for clock in clocks)
                    or 2 * len(words & said_words) < len(words)):
                raise PluginError(taint.refused_say(now=ts), "after_untrusted", 409)

    def own_start_words():
        own_words(first.get("label"))
        if first.get("about"):
            own_words(first["about"])

    def edit_one(draft, raw):
        if not isinstance(raw, dict):
            raise PluginError("Send each edit as an object.", "bad_request")
        action = raw.get("do")
        fields = {key: val for key, val in raw.items() if key != "do"}
        if action == "set" and set(fields) == {"field", "value"} and isinstance(fields["field"], str):
            values = fields["value"]
            own_words(*(values if isinstance(values, list) and values else [values]))
            _edit(draft, action, {fields["field"]: values}, "rivia")
        elif action in ("add", "change", "remove"):
            target = next((item for item in draft["items"] if item["id"] == fields.get("id")), {})
            if action == "remove":
                if set(fields) != {"id"}:
                    raise PluginError("Send the part number to remove.", "bad_request")
                # An outside passage can't cause a deletion by repeating an item.
                own_words(None)
            else:
                _chat_part(fields, target)
                if action == "change" and set(fields) == {"id"}:
                    raise PluginError("No fields to change.", item_id=target.get("id"))
                text = [value for key, value in fields.items() if key in ("title", "text", "name")]
                if (any(fields.get(key) is not None for key in ("check", "from"))
                        or fields.get("kind") == "hard"
                        or target.get("kind") == "hard"
                        or (target and fields.get("type", target["type"]) != target["type"])):
                    own_words(None)
                if fields.get("when") is not None:
                    text.append(_schedule_words(fields["when"]))
                own_words(*(text or [None]))
            _edit(draft, action, fields, "rivia")
        elif action == "move_in" and set(fields) == {"connector", "ids"} and isinstance(fields["ids"], list):
            import rivia_rules as rules

            own_words(None)
            sources = _rule_sources([{"connector": fields["connector"], "id": rid} for rid in fields["ids"]])
            tools = rules._connector_tools_map()[sources[0]["connector"]]
            for source in sources:
                raw_rule = {key: source[key] for key in ("kind", "text", "check")}
                check = raw_rule["check"]
                if check and check["type"] == "quiet_hours" and not check["tools"]:
                    scoped_tools = sorted(tool for tool in tools if tool not in rules.NEVER_BLOCKED_TOOLS)
                    if not scoped_tools:
                        raise PluginError("This connector has no tools for quiet hours.", item_id=draft["next_id"])
                    raw_rule["check"] = {**check, "tools": scoped_tools}
                item = _item({"type": "rule", **raw_rule}, draft["next_id"], "rivia")
                _mark_in(draft, item, [source])
                draft["items"].append(item)
                draft["next_id"] += 1
        elif action == "move_out" and set(fields) == {"id", "connector"}:
            own_words(None)
            _move_out(draft, fields["id"], fields["connector"])
        else:
            raise PluginError("Choose start, set, add, change, remove, move_in or move_out.", "bad_request")

    def change(db):
        if starting:
            own_start_words()
            row = _create(db, first.get("label"), first.get("about", ""), ts)
        else:
            _pending_move(db, name)
            rows = _rows(name, db=db)
            if not rows:
                raise PluginError("There is no plugin with that name.", "not_found", 404)
            row = rows[0]
            _check_version(row, version)
        draft = row["draft"]
        about_changed = starting and bool(draft["about"])
        removed = False
        problems = []
        example = ""
        for number, raw in enumerate(changes[int(starting):], start=1 + int(starting)):
            try:
                edit_one(draft, raw)
                removed |= raw["do"] == "remove"
                about_changed |= raw["do"] == "set" and raw["field"] == "about"
            except PluginError as exc:
                if exc.status != 400 or len(changes) == 1:
                    raise
                problem, _, sample = str(exc).partition(" Example: ")
                problems.append(f"Change {number}. {problem}")
                example = example or sample
        if problems:
            raise PluginError(" ".join(problems) + (f" Example: {example}" if example else ""))
        if removed and not draft["items"] and row["live"] is None:
            return _save(db, row["name"], None, None, 0, None, ts), ""
        if not starting or len(changes) > 1:
            db.execute("update plugins set draft=?, version=version+1, updated=? where name=?",
                       (json.dumps(draft), ts, row["name"]))
        return _rows(row["name"], db=db)[0], draft["about"] if removed and not about_changed else ""

    if starting:
        _field("label", first.get("label"))
        _field("about", first.get("about", ""))
        own_start_words()
    row, about = _write(change)
    if not row:
        return {"ok": True, "deleted": name}
    reply = {"ok": True, "plugin": _view(row)}
    if about:
        reply["say"] = f"The description still says: {about}. Change it if it no longer fits."
    return reply


def plugin_parts(wish):
    import rivia_builder as builder

    if not isinstance(wish, str) or not wish.strip():
        raise PluginError("Describe what the plugin should do.", "bad_request")
    groups = {"tool": "tools", "skill": "skills", "routine": "routines"}
    result = {"ok": True, "types": TYPES, "connectors": [], "tools": [], "skills": [], "routines": [],
              "plugins": screen()["plugins"]}
    result["connectors"] = [connector_view(conn["name"]) for conn in builder._live_connectors()]
    targets = [target for target in builder._reuse_targets() if target["kind"] in groups]
    words = builder._content_words(wish)
    ranked = sorted(targets, key=lambda target: (-len(words & builder._content_words(target["text"])), target["name"]))
    for target in ranked:
        group = result[groups[target["kind"]]]
        if len(group) < 5 and words & builder._content_words(target["text"]):
            group.append({"name": target["name"], "say": target["text"]})
    return result


def tick(now=None):
    """Catch up recent slots on every tick. The queue claims each slot only once."""
    import rivia_routines as routines
    import rivia_speak as speak

    ts = _now(now)
    start = ts - 2 * 3600
    for plugin in live_plugins():
        if not plugin["on"]:
            continue
        for item in plugin["items"]:
            if item["type"] != "routine":
                continue
            since = max(plugin.get("routines_enabled_at", 0),
                        plugin.get("routine_live_since", {}).get(str(item["id"]), 0))
            for slot in routines._slots_in_range(item["when"], max(start, since), ts,
                                                 start_inclusive=True, end_inclusive=True):
                day_id = f'plugin:{plugin["name"]}:{item["id"]}:{slot:%Y-%m-%d}'
                speak.enqueue(item["text"], plugin["label"], "routine", f"{day_id}T{slot:%H%M}",
                              now=ts, once=True, legacy_slot_id=day_id, legacy_slot_at=slot.timestamp())
