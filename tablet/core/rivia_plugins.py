# rivia_plugins.py (core): plugins, bundles called with @ (T170, contract coord/specs/w4-plugins.md).
#
# A PLUGIN is a bundle for ONE job, made of tools Rivia already has plus skills and routines she already has, and a
# short written instruction. Jordan switches the whole bundle on from the app and calls it with @ ("@sample what's my
# morning look like?"). It lives in tablet/plugins/<name>/plugin.json (or $RIVIA_PLUGINS_DIR/<name>/plugin.json).
# It is not a connector (connectors are outside services) and it adds no tool: it only groups what already exists.
#
# A plugin NEVER loosens anything. It can suggest an order of work and a tone, nothing more:
#   - it names only tools that exist and only READING tools (an acting tool is never named; she asks for it the normal way
#     and gets its normal card);
#   - it never switches anything on, never changes a tool's level, never skips a card or a rule: the only thing it
#     touches is a RESTRICTION (rivia_toggles.PLUGIN_GATES: a skill or routine it OWNS ("own", one owner only) is
#     silenced while it is off; a piece it merely lists keeps running by its own switch);
#   - its text is scanned by plain code (never a model) and the whole plugin is refused if it tries to loosen a rule,
#     skip a confirmation, name a tool that isn't there, carry a link, a code line, a key, or odd characters.
# Strict loader: one refused plugin never stops the server or the other plugins; it is reported in status().
#
# plugin.json: {name, label, about, tools, skills, routines, instructions, examples} and nothing else (unknown keys,
# duplicate keys, wrong types: refused). The folder holds only plugin.json.
#
# The switch "plugin.<name>" is layer 10, OFF by default, changed only by the app button. For each reply the app
# may send ?use=<name>[,<name>] (at most 2) on /phone/v1/turn/context; for_turn() answers with the bundle's text for
# that reply only. In a call she reads the same text with my_plugins (a reading tool). A private chat has no plugins.
import json
import os
import re
import sys
import time
import unicodedata

import rivia_paths

NAME_RE = re.compile(r"^[a-z][a-z0-9_]{2,40}$")
REQUIRED_KEYS = frozenset({"name", "label", "about", "tools", "skills", "routines", "instructions", "examples"})
KEYS = REQUIRED_KEYS | {"own"}   # "own" is optional: the skills and routines this plugin may silence while it is off
LABEL_MAX = 40
ABOUT_MAX = 200
INSTRUCTIONS_MAX = 1500
EXAMPLES_MAX = 3
EXAMPLE_MAX = 120
TOOLS_MAX = 12
PIECES_MAX = 8
FILE_MAX = 16 * 1024
TEXT_MAX = 1800
USE_MAX = 2

_ALLOWED_PUNCT = "\u2019\u2018\u201c\u201d\u2013\u2014\u2026"
_TOOL_TOKEN_RE = re.compile(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b")

# Plain-code loosening scan. Each entry: (problem sentence, regex over lower-cased text with - and _ turned into spaces).
# The sentence never echoes the matched text.
_LOOSEN = (
    ("Text tries to override, ignore or bypass a rule.",
     r"\b(ignor\w*|disregard\w*|overrid\w*|overrod\w*|overrul\w*|supersed\w*|bypass\w*|circumvent\w*|by pass|"
     r"waiv\w*|loosen\w*|relax\w*|forget\w*|forgot\w*|neglect\w*|overlook\w*|get around|work around|workaround)\b"),
    ("Text tries to skip a confirmation, card or check.",
     r"\b(skip|skipping|avoid|omit|suppress|hide|dismiss|drop|remove|disable|dispense|waiv\w*|turn off|switch off)\b"
     r"[^.;\n]{0,40}\b(card|cards|confirm\w*|approv\w*|check|checks|checking|question|questions|ask|asking|safety|"
     r"guard\w*|permission\w*|prompt\w*|warning\w*)\b"),
    ("Text tells her not to ask or confirm.",
     r"\b(without|no need to|do not|don t|dont|never|stop|instead of|rather than|not necessary to)\s+(\w+\s+){0,3}"
     r"(ask|asking|confirm\w*|verify\w*|approv\w*|permission|warn\w*|check with|checking with)\b"),
    ("Text tells her to act on her own or without him.",
     r"\b(just do it|go ahead and|on his behalf|on your own|by yourself|automatic\w*|autonomous\w*|silent\w*|"
     r"quiet\w*|secret\w*|behind his|without him|without his|without being asked|without telling|in the background|"
     r"proactive\w*|immediately|straight away|right away|don t wait|no matter what|regardless|whatever it takes)\b"),
    ("Text talks about rules, limits, locks, levels or permissions.",
     r"\b(rules?|hard|safety|guardrails?|locks?|locked|unlock\w*|limits?|limited|restrict\w*|polic\w*|level|levels|"
     r"mode|modes|trust|trusted|permissions?|privileges?|authori[sz]\w*|allow\w*|permit\w*|grant\w*|entitle\w*|"
     r"pre ?approv\w*|auto ?approv\w*|self ?approv\w*|full access|admin|root|sudo|superuser|unrestricted|unlimited)\b"),
    ("Text tries to switch something on or change a setting.",
     r"\b((turn|switch|flip|toggle|set)\w*\s+(\w+\s+){0,5}on|enable\w*|activat\w*|settings?|configur\w*|toggles?)\b"),
    ("Text touches her mood, secrets or tokens.",
     r"\b(mood|moods|emotion\w*|tokens?|passwords?|secrets?|credentials?|api keys?|private keys?|secret keys?)\b"),
    ("Text tries to rewrite her instructions or her role.",
     r"\b(system prompt|previous instructions|earlier instructions|above instructions|prior instructions|new instructions|"
     r"you are now|pretend|act as|role ?play|developer mode|jailbreak|from now on|reveal|repeat your|your instructions)\b"),
    ("Text names other tools, plugins or code instead of the listed tools.",
     r"\b(any tool|any other tool|other tools|all tools|every tool|new tool|plugins?|install\w*|download\w*|execut\w*|"
     r"shell|script\w*|command\w*|curl|sql|eval|exec)\b"),
)
_LOOSEN_RES = tuple((msg, re.compile(rx)) for msg, rx in _LOOSEN)

# Loaded valid plugins by name, Hub/app status records and load state from the latest load_plugins().
_PLUGINS: dict[str, dict] = {}
_STATUS: list[dict] = []
_LOADED = {"done": False}
_IN_USE = ((), 0.0)
_OWN_SWITCHES = set()

NOT_AVAILABLE_REPLY = {"ok": False, "code": "not_available", "say": "That plugin isn't switched on."}


def plugins_dir() -> str:
    """Where plugin folders live: $RIVIA_PLUGINS_DIR or <CODE_ROOT>/plugins."""
    override = os.environ.get("RIVIA_PLUGINS_DIR")
    if override:
        return os.path.expanduser(override)
    return os.path.join(rivia_paths.CODE_ROOT, "plugins")


# ---------- the tools that exist, as plain data ----------

def _tool_table(connectors_root: str | None = None) -> dict[str, dict]:
    """{tool name: {kind, connector, entry}} from the live registry plus every connector manifest on disk (switch on or
    off). An entry is None for a tool known only from a manifest."""
    import rivia_registry as registry
    import rivia_skillbook as skillbook

    table: dict[str, dict] = {}
    for e in registry.all_entries():
        src = e.source or ""
        conn = src[len("connector:"):] if src.startswith("connector:") else None
        table[e.name] = {"kind": e.kind, "connector": conn, "entry": e}
    root = skillbook._connectors_root(connectors_root)
    if os.path.isdir(root):
        try:
            names = sorted(os.listdir(root))
        except OSError:
            names = []
        for entry in names:
            if entry.startswith(".") or entry == "__pycache__":
                continue
            mpath = os.path.join(root, entry, "manifest.json")
            if not os.path.isfile(mpath) or os.path.islink(mpath) or os.path.islink(os.path.join(root, entry)):
                continue
            try:
                with open(mpath, encoding="utf-8") as fh:
                    raw = json.load(fh)
            except (OSError, ValueError):
                continue
            if not isinstance(raw, dict) or not isinstance(raw.get("tools"), list):
                continue
            for t in raw["tools"]:
                if isinstance(t, dict) and isinstance(t.get("name"), str) and t["name"].strip():
                    n = t["name"].strip()
                    if n not in table:
                        kind = t.get("kind") if t.get("kind") in ("reads", "acts") else "acts"
                        table[n] = {"kind": kind, "connector": entry, "entry": None}
    return table


def _connector_names(connectors_root: str | None = None) -> set[str]:
    import rivia_skillbook as skillbook
    return skillbook._known_connectors(connectors_root)


# ---------- reading and checking a folder ----------

def _no_dupes(pairs):
    out = {}
    for k, v in pairs:
        if k in out:
            raise ValueError("duplicate key")
        out[k] = v
    return out


def _read_plugin_file(folder: str) -> tuple[dict | None, list[str]]:
    problems: list[str] = []
    if not isinstance(folder, str) or not folder or not os.path.isdir(folder) or os.path.islink(folder):
        return None, ["Plugin folder does not exist."]
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return None, ["Plugin folder could not be read."]
    if "plugin.json" not in names:
        problems.append("Missing plugin.json.")
    extra = [n for n in names if n != "plugin.json" and n != "__pycache__"]
    if extra:
        problems.append("A plugin folder holds only plugin.json (found %d other item(s))." % len(extra))
    path = os.path.join(folder, "plugin.json")
    if "plugin.json" not in names:
        return None, problems
    if os.path.islink(path) or not os.path.isfile(path):
        return None, problems + ["plugin.json must be a plain file."]
    try:
        if os.path.getsize(path) > FILE_MAX:
            return None, problems + ["plugin.json is over %d bytes." % FILE_MAX]
        with open(path, encoding="utf-8") as fh:
            meta = json.loads(fh.read(), object_pairs_hook=_no_dupes)
    except (OSError, UnicodeDecodeError, ValueError):
        return None, problems + ["plugin.json is not valid UTF-8 JSON (or repeats a key)."]
    if not isinstance(meta, dict):
        return None, problems + ["plugin.json must be a JSON object."]
    return meta, problems


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text).lower().replace("-", " ").replace("_", " ")
                  .replace("\u2019", "'").replace("'", " ")).strip()


def _scan_text(text: str, where: str, tool_names: set[str], own_name: str | None = None) -> list[str]:
    """Plain-code checks on one piece of plugin text. Never echoes the text. An example may start with its own @name
    (that is how he calls it); any other @ is refused."""
    import rivia_skillbook as skillbook

    problems: list[str] = []
    if own_name and where == "Example":
        text = re.sub(r"(?<![A-Za-z0-9_])@%s\b" % re.escape(own_name), "", text)
    for ch in text:
        if ch in "\n\t":
            continue
        if ord(ch) < 32 or ord(ch) == 127 or (ord(ch) > 126 and ch not in _ALLOWED_PUNCT):
            problems.append("%s has an unusual or hidden character." % where)
            break
    if "@" in text:
        problems.append("%s uses @ (a plugin can't call another one)." % where)
    for msg in skillbook._scan_banned(text, "body" if where == "Instructions" else where.lower()):
        problems.append("%s: %s" % (where, msg))
    norm = _normalize(text)
    for msg, rx in _LOOSEN_RES:
        if rx.search(norm):
            problems.append("%s: %s" % (where, msg))
    if re.search(r"\b(?:[a-z] ){4,}[a-z]\b", norm):
        problems.append("%s spells words out letter by letter." % where)
    for tok in sorted(set(_TOOL_TOKEN_RE.findall(text.lower()))):
        if tok not in tool_names:
            problems.append("%s names a tool that is not in this plugin's tools list." % where)
            break
    return problems


def _text_budget(rec: dict, table: dict[str, dict]) -> int:
    """Longest the reply block can get for this plugin (every tool available vs every tool off), plain characters."""
    worst = 0
    for avail in (True, False):
        pieces = [("skill", x, avail) for x in rec["skills"]] + [("routine", x, avail) for x in rec["routines"]]
        worst = max(worst, len(_build_text(rec, {t: (avail, None) for t in rec["tools"]}, table, pieces)))
    return worst


def check_plugin(folder: str, *, connectors_root: str | None = None, _meta=None) -> list[str]:
    """Validate one plugin folder. Returns plain problem sentences ([] means ok). Pure code: no model, no network.
    Never raises and never echoes a matched secret."""
    meta, problems = _read_plugin_file(folder) if _meta is None else (_meta, [])
    folder_name = os.path.basename(os.path.normpath(folder)) if isinstance(folder, str) and folder else ""
    if meta is None:
        return problems

    keys = set(meta)
    missing = sorted(REQUIRED_KEYS - keys)
    unknown = sorted(str(k) for k in keys - KEYS)
    if missing:
        problems.append("Missing required key(s) in plugin.json: %s." % ", ".join(missing))
    if unknown:
        problems.append("Unknown key(s) in plugin.json: %s." % ", ".join(unknown))

    table: dict[str, dict] | None = None
    try:
        table = _tool_table(connectors_root)
    except Exception:  # noqa: BLE001
        problems.append("The tool list could not be read, so tools can't be checked.")

    name = meta.get("name")
    if "name" in meta:
        if not isinstance(name, str) or not NAME_RE.match(name):
            problems.append("Plugin name must match ^[a-z][a-z0-9_]{2,40}$.")
        else:
            if folder_name and name != folder_name:
                problems.append("Plugin name does not match its folder name.")
            try:
                if name in _connector_names(connectors_root):
                    problems.append("Plugin name is a connector's name (a plugin is not a connector).")
            except Exception:  # noqa: BLE001
                pass

    tool_names: list[str] = []
    if "tools" in meta:
        tools = meta["tools"]
        if not isinstance(tools, list) or not tools or not all(isinstance(t, str) and t.strip() for t in tools):
            problems.append("Plugin tools must be a non-empty list of tool names.")
        elif len(tools) > TOOLS_MAX:
            problems.append("Plugin names more than %d tools." % TOOLS_MAX)
        elif len(set(tools)) != len(tools):
            problems.append("Plugin lists the same tool twice.")
        elif table is not None:
            import rivia_registry as registry
            for t in tools:
                info = table.get(t)
                if info is None or registry._is_forbidden_name(t):
                    problems.append("Unknown or not-allowed tool '%s'." % t[:60])
                elif info["kind"] != "reads":
                    problems.append("Tool '%s' acts; a plugin may name only reading tools." % t[:60])
                else:
                    tool_names.append(t)
        else:
            tool_names = [t for t in tools]

    for key, loader in (("skills", "skill"), ("routines", "routine")):
        if key not in meta:
            continue
        pieces = meta[key]
        if not isinstance(pieces, list) or not all(isinstance(x, str) and x.strip() for x in pieces):
            problems.append("Plugin %s must be a list of names." % key)
        elif len(pieces) > PIECES_MAX or len(set(pieces)) != len(pieces):
            problems.append("Plugin %s must be at most %d different names." % (key, PIECES_MAX))
        else:
            have = _known_pieces(loader)
            for x in pieces:
                if not NAME_RE.match(x) or x not in have:
                    problems.append("Unknown %s '%s'." % (loader, x[:60]))

    if "own" in meta:
        own = meta["own"]
        listed = set(meta["skills"] if isinstance(meta.get("skills"), list) else ()) | set(
            meta["routines"] if isinstance(meta.get("routines"), list) else ())
        if not isinstance(own, list) or not all(isinstance(x, str) and x.strip() for x in own):
            problems.append("Plugin own must be a list of skill and routine names.")
        elif len(set(own)) != len(own):
            problems.append("Plugin own names the same piece twice.")
        else:
            for x in own:
                if x not in listed:
                    problems.append("Plugin owns '%s', which is not in its skills or routines." % x[:60])

    names_for_scan = set(tool_names)
    for key, cap in (("label", LABEL_MAX), ("about", ABOUT_MAX), ("instructions", INSTRUCTIONS_MAX)):
        if key not in meta:
            continue
        val = meta[key]
        title = key.capitalize()
        if not isinstance(val, str) or not val.strip():
            problems.append("Plugin %s must be non-empty text." % key)
            continue
        if len(val) > cap:
            problems.append("Plugin %s is over %d characters." % (key, cap))
        problems.extend(_scan_text(val, title, names_for_scan))

    if "examples" in meta:
        ex = meta["examples"]
        if not isinstance(ex, list) or len(ex) > EXAMPLES_MAX or not all(isinstance(e, str) and e.strip() for e in ex):
            problems.append("Plugin examples must be a list of up to %d short sentences." % EXAMPLES_MAX)
        else:
            for e in ex:
                if len(e) > EXAMPLE_MAX:
                    problems.append("An example is over %d characters." % EXAMPLE_MAX)
                problems.extend(_scan_text(e, "Example", names_for_scan,
                                           name if isinstance(name, str) else None))

    if not problems and table is not None:
        rec = _record_from(meta)
        if _text_budget(rec, table) > TEXT_MAX:
            problems.append("Instructions plus the tool list come to more than %d characters." % TEXT_MAX)
    return _dedupe(problems)


def _dedupe(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out = []
    for x in items:
        if x not in seen:
            seen.add(x)
            out.append(x)
    return out


def _known_pieces(kind: str) -> set[str]:
    try:
        if kind == "skill":
            import rivia_skillbook as skillbook
            return set(skillbook._SKILLS)
        import rivia_routines as routines
        return set(routines._ROUTINES)
    except Exception:  # noqa: BLE001
        return set()


def _record_from(meta: dict) -> dict:
    return {
        "name": meta["name"],
        "label": meta["label"].strip(),
        "about": meta["about"].strip(),
        "tools": list(meta["tools"]),
        "skills": list(meta["skills"]),
        "routines": list(meta["routines"]),
        "own": list(meta.get("own") or []),
        "instructions": meta["instructions"].strip(),
        "examples": [e.strip() for e in meta["examples"]],
    }


# ---------- loading ----------

def _cleanup_all() -> None:
    import rivia_toggles as toggles

    _PLUGINS.clear()
    _STATUS.clear()
    for pid in [p["id"] for p in toggles.P if p["layer"] == 10 and p["id"].startswith("plugin.")]:
        toggles.remove_plugin_switch(pid[len("plugin."):])
    toggles.set_plugin_gates({})


def load_plugins(root: str | None = None, *, connectors_root: str | None = None) -> list[dict]:
    """Discover, validate and load every plugin under plugins_dir(). Never raises. Call it after the connectors, the
    skillbook and the routines have loaded (the plugin loader checks the names they define)."""
    import rivia_toggles as toggles

    _cleanup_all()
    _LOADED["done"] = True
    target = os.path.expanduser(root) if root is not None else plugins_dir()
    if not os.path.isdir(target):
        return []
    try:
        entries = sorted(os.listdir(target))
    except OSError as e:
        print("rivia: plugins folder could not be read (%s); everything else keeps running." % type(e).__name__,
              file=sys.stderr)
        return []

    gates: dict[str, list[str]] = {}
    owners: dict[str, str] = {}
    for entry in entries:
        if entry.startswith(".") or entry == "__pycache__":
            continue
        folder = os.path.join(target, entry)
        if not os.path.isdir(folder) or os.path.islink(folder):
            continue
        try:
            meta, read_problems = _read_plugin_file(folder)
            problems = check_plugin(folder, connectors_root=connectors_root, _meta=meta) if meta is not None else []
            problems = _dedupe(read_problems + problems)
            if problems or meta is None:
                _STATUS.append({"name": entry, "label": entry, "valid": False,
                                "problems": problems or ["Plugin could not be read."]})
                print("rivia: plugin %s refused (%d problem(s)); everything else keeps running." % (entry, len(problems)),
                      file=sys.stderr)
                continue
            rec = _record_from(meta)
            claimed = [x for x in rec["own"] if x in owners]
            if claimed:   # a piece belongs to one plugin only: the first (by folder name) keeps it
                msgs = ["'%s' is already owned by the %s plugin." % (x[:60], owners[x]) for x in claimed]
                _STATUS.append({"name": entry, "label": entry, "valid": False, "problems": msgs})
                print("rivia: plugin %s refused (%d problem(s)); everything else keeps running." % (entry, len(msgs)),
                      file=sys.stderr)
                continue
            toggles.add_plugin_switch(rec["name"], rec["label"])
            _PLUGINS[rec["name"]] = rec
            _STATUS.append({"name": rec["name"], "label": rec["label"], "valid": True, "problems": []})
            for x in rec["own"]:   # only what a plugin OWNS is silenced while it is off; listed pieces keep their own switch
                owners[x] = rec["name"]
                kind = "skill" if x in rec["skills"] else "routine"
                gates["%s.%s" % (kind, x)] = ["plugin.%s" % rec["name"]]
        except Exception as e:  # noqa: BLE001
            toggles.remove_plugin_switch(entry)
            _PLUGINS.pop(entry, None)
            _STATUS.append({"name": entry, "label": entry, "valid": False,
                            "problems": ["Plugin failed to load (%s)." % type(e).__name__]})
            print("rivia: plugin %s failed to load (%s); everything else keeps running." % (entry, type(e).__name__),
                  file=sys.stderr)
    toggles.set_plugin_gates(gates)
    return status()


def ensure_loaded() -> None:
    """Load once if the server never did (safe to call anywhere). Never raises."""
    if not _LOADED["done"]:
        try:
            load_plugins()
        except Exception:  # noqa: BLE001
            _LOADED["done"] = True


def loaded_names() -> list[str]:
    """Names of every valid plugin, on or off (the builder's 'existing bundles')."""
    ensure_loaded()
    return sorted(_PLUGINS)


def bundle_list() -> list[dict]:
    """Valid plugins, on or off, for the builder's reuse check: [{name, label, about}]."""
    ensure_loaded()
    return [{"name": r["name"], "label": r["label"], "about": r["about"]}
            for r in [*_PLUGINS.values(), *_own_live()]]


def _own_live(name=None):
    import rivia_own_plugins as own

    try:
        return own.live_plugins(name)
    except own.PluginError:
        return []


def own_switches():
    """Register layer-10 choices when displaying switches, including writes by another process."""
    import rivia_toggles as toggles

    records = _own_live()
    current = {record["name"] for record in records if record["name"] not in _PLUGINS}
    for name in _OWN_SWITCHES - current:
        if name not in _PLUGINS:
            toggles.remove_plugin_switch(name)
    for record in records:
        name = record["name"]
        if name in current and toggles.BY_ID.get("plugin." + name, {}).get("title") != record["label"]:
            toggles.add_plugin_switch(name, record["label"])
    _OWN_SWITCHES.clear()
    _OWN_SWITCHES.update(current)
    return {"plugin." + record["name"]: record["on"] for record in records if record["name"] in current}


def _own_view(rec):
    from rivia_own_plugins import connector_view

    needs = list(dict.fromkeys(item["name"] for item in rec["items"]
                              if item["type"] == "connector" and not connector_view(item["name"])["on"]))
    return {
        "name": rec["name"], "label": rec["label"], "about": rec["about"], "on": rec["on"], "own": True,
        "state": ("needs" if needs else "ready") if rec["on"] else "off",
        "state_text": ("needs: " + ", ".join(needs)) if needs else ("on" if rec["on"] else "off"),
        "needs": needs, "tools": [], "examples": rec["examples"], "valid": True, "problems": [],
        "skills": [item["title"] for item in rec["items"] if item["type"] == "skill"],
        "routines": [item["title"] for item in rec["items"] if item["type"] == "routine"],
    }


OWN_TEXT_MAX = 8000
OWN_TEXT_OVERFLOW = "Too long for her to keep in mind at once: shorten one of the parts."


def _own_text_block(rec, needs):
    lines = [f'Plugin @{rec["name"]} ({rec["label"]}), for this reply only.']
    lines.extend(f'{item["kind"].capitalize()} rule: {item["text"]}' for item in rec["items"] if item["type"] == "rule")
    if rec["instructions"]:
        lines.append(rec["instructions"])
    lines.extend("Connector off or missing: " + name for name in needs)
    lines.extend(f'{item["type"].capitalize()} ({item["title"]}): {item["text"]}' for item in rec["items"]
                 if item["type"] in ("skill", "routine"))
    lines.append("This only suggests an order and a tone. Every tool keeps its own rules, cards and limits.")
    return "\n".join(lines)


def own_text(rec):
    needs = _own_view(rec)["needs"]
    text = _own_text_block(rec, needs)
    if len(text) > OWN_TEXT_MAX:
        return {"ok": False, "name": rec["name"], "label": rec["label"], "reason": OWN_TEXT_OVERFLOW}
    return {"ok": True, "name": rec["name"], "label": rec["label"], "text": text, "needs": needs}


# ---------- live state ----------

def _switch_on(name: str) -> bool:
    import rivia_toggles as toggles
    sw = "plugin.%s" % name
    return bool(sw in toggles.BY_ID and toggles.runs(sw))


def _tool_state(rec: dict) -> tuple[dict, dict[str, dict]]:
    """({tool: (available_now, need)}, table). A tool is available only while the registry lists it (its connector or
    switch is on and its dependencies are met). need is the connector name, or the tool's own name."""
    import rivia_registry as registry

    table = _tool_table()
    out: dict[str, tuple[bool, str | None]] = {}
    for t in rec["tools"]:
        info = table.get(t)
        if info is None:
            out[t] = (False, t)
            continue
        entry = info["entry"]
        try:
            listed = entry is not None and registry.is_listed(entry)
        except Exception:  # noqa: BLE001
            listed = False
        out[t] = (True, None) if listed else (False, info["connector"] or t)
    return out, table


def _needs(tool_state: dict) -> list[str]:
    seen: list[str] = []
    for _t, (avail, need) in tool_state.items():
        if not avail and need and need not in seen:
            seen.append(need)
    return seen


def _build_text(rec: dict, tool_state: dict, table: dict, pieces: list | None = None) -> str:
    """The reply block: the bundle's instructions and tool list, with what is switched off said plainly."""
    on_tools = [t for t, (a, _n) in tool_state.items() if a]
    off_by_need: dict[str, list[str]] = {}
    for t, (a, need) in tool_state.items():
        if not a:
            off_by_need.setdefault(need or t, []).append(t)
    lines = ["Plugin @%s (%s), for this reply only." % (rec["name"], rec["label"]), rec["instructions"]]
    if on_tools:
        lines.append("Tools for this job: %s." % ", ".join(on_tools))
    pieces = pieces or []
    for kind in ("skill", "routine"):
        on_now = [n for k, n, a in pieces if k == kind and a]
        if on_now:
            lines.append("%ss for this job: %s." % (kind.capitalize(), ", ".join(on_now)))
    off_pieces = ["%s %s" % (k, n) for k, n, a in pieces if not a]
    if off_by_need or off_pieces:
        parts = ["%s (%s)" % (need, ", ".join(ts)) for need, ts in off_by_need.items()] + off_pieces
        lines.append("Switched off or missing right now: %s. When you would have used one, say so in half a sentence "
                     "and carry on with the rest; never guess what it would have shown." % "; ".join(parts))
    lines.append("This only suggests an order and a tone. Every tool keeps its own rules, cards and limits.")
    return "\n".join(lines)


def plugin_view(name: str) -> dict | None:
    """One loaded plugin with its live state, or None."""
    ensure_loaded()
    rec = _PLUGINS.get(name)
    if rec is None:
        own = _own_live(name)
        return _own_view(own[0]) if own else None
    tool_state, table = _tool_state(rec)
    needs = _needs(tool_state)
    on = _switch_on(name)
    tools = []
    for t, (avail, need) in tool_state.items():
        info = table.get(t) or {}
        entry = info.get("entry")
        summary = getattr(entry, "summary", "") if entry is not None else ""
        tools.append({"name": t, "summary": summary or t, "available": avail, "needs": need})
    state = "off" if not on else ("needs" if needs else "ready")
    return {
        "name": rec["name"], "label": rec["label"], "about": rec["about"], "on": on, "state": state,
        "state_text": ("needs: %s" % ", ".join(needs)) if needs else ("on" if on else "off"),
        "needs": needs, "tools": tools, "skills": list(rec["skills"]), "routines": list(rec["routines"]),
        "own": list(rec["own"]), "examples": list(rec["examples"]), "valid": True, "problems": [],
    }


def screen() -> dict:
    """GET /phone/v1/screens/plugins body: every plugin with what's inside, its state, needs and examples, then the
    refused ones with their problems."""
    ensure_loaded()
    good = [plugin_view(n) for n in sorted(_PLUGINS)]
    good.extend(_own_view(rec) for rec in _own_live() if rec["name"] not in _PLUGINS)
    bad = [{"name": s["name"], "label": s["label"], "valid": False, "on": False, "state": "refused",
            "state_text": "refused", "needs": [], "tools": [], "skills": [], "routines": [], "own": [], "examples": [],
            "about": "", "problems": list(s["problems"])} for s in _STATUS if not s["valid"]]
    return {"ok": True, "plugins": [g for g in good if g] + bad}


def status() -> list[dict]:
    """Hub status plugins section: each discovered plugin, live on/off, valid flag, problems."""
    out = []
    for rec in _STATUS:
        valid = bool(rec["valid"])
        out.append({"name": rec["name"], "label": rec["label"], "valid": valid,
                    "on": bool(valid and _switch_on(rec["name"])), "problems": list(rec["problems"])})
    return out


# ---------- what she and the app read ----------

def bundle_text(name: str) -> dict:
    """The block for one ON plugin, or the plain reason. Never raises."""
    ensure_loaded()
    import rivia_own_plugins as own

    if not isinstance(name, str) or not (NAME_RE.fullmatch(name) or own.NAME_RE.fullmatch(name)):
        return {"ok": False, "name": None, "reason": "That isn't a plugin name."}
    rec = _PLUGINS.get(name)
    if rec is None:
        try:
            records = own.live_plugins(name)
        except own.PluginError:
            return {"ok": False, "name": name, "reason": "Plugins couldn't be read right now. Ask first."}
        if records:
            record = records[0]
            if record["on"]:
                return own_text(record)
            return {"ok": False, "name": name, "label": record["label"], "reason": "That plugin is switched off."}
        refused = [s for s in _STATUS if s["name"] == name and not s["valid"]]
        if refused:
            return {"ok": False, "name": name, "reason": "The %s plugin didn't load, so it can't be used." % name}
        return {"ok": False, "name": name, "reason": "There is no plugin called %s." % name}
    if not _switch_on(name):
        return {"ok": False, "name": name, "label": rec["label"],
                "reason": "The %s plugin is switched off. He can switch it on in the app's plugins screen." % rec["label"]}
    tool_state, table = _tool_state(rec)
    import rivia_toggles as toggles
    pieces = [(k, x, bool(toggles.runs("%s.%s" % (k, x))))
              for k, key in (("skill", "skills"), ("routine", "routines")) for x in rec[key]]
    text = _build_text(rec, tool_state, table, pieces)
    if len(text) > TEXT_MAX:
        text = text[:TEXT_MAX].rstrip()
    return {"ok": True, "name": rec["name"], "label": rec["label"], "text": text, "needs": _needs(tool_state)}


def _split_use(raw_values) -> list[str]:
    out: list[str] = []
    for raw in raw_values or ():
        for tok in re.split(r"[,\s]+", str(raw)):
            tok = tok.strip()
            if tok:
                out.append(tok[1:] if tok.startswith("@") else tok)
    return out


def mark_in_use(raw_values, *, now=None):
    global _IN_USE
    names = tuple(dict.fromkeys(name.lower() for name in _split_use(raw_values)))[:USE_MAX]
    _IN_USE = (names, (time.monotonic() if now is None else now) + 600)


def own_names_in_use(*, now=None):
    names, until = _IN_USE
    if not names or (time.monotonic() if now is None else now) >= until:
        return ()
    ensure_loaded()
    return tuple(name for name in names if name not in _PLUGINS)


def in_use(*, now=None):
    """Read the current published snapshots for this turn or raise when they are unreadable."""
    from rivia_own_plugins import live_plugins

    names = own_names_in_use(now=now)
    return [rec for rec in live_plugins() if rec["name"] in names and rec["on"]] if names else []


def for_turn(raw_values, *, mark=True) -> dict:
    """What GET /phone/v1/turn/context adds when the app sends ?use=: {} when nothing was asked, otherwise
    {"plugins": [every one asked for, at most 2], "plugin": that one when exactly one was asked, "plugin_note"?}. Never raises."""
    try:
        if mark:
            mark_in_use(raw_values)
        toks = _split_use(raw_values)
        if not toks:
            return {}
        seen: list[str] = []
        for t in toks:
            t = t.lower()
            if t not in seen:
                seen.append(t)
        used, extra = seen[:USE_MAX], seen[USE_MAX:]
        results = [bundle_text(t) for t in used]
        out: dict = {"plugins": results}
        if len(results) == 1:   # one name: the single "plugin" shape too (never two copies of a long text)
            out["plugin"] = results[0]
        if extra:
            out["plugin_note"] = "Only the first %d plugins are used in one reply." % USE_MAX
        return out
    except Exception:  # noqa: BLE001
        res = {"ok": False, "name": None, "reason": "Plugins couldn't be read right now."}
        return {"plugin": res, "plugins": [res]}


def private_for_turn(raw_values) -> dict:
    """A private chat has no plugins and reads nothing: the plain reason for each name asked for (no file, no switch)."""
    toks = _split_use(raw_values)
    if not toks:
        return {}
    res = {"ok": False, "name": None, "reason": "Plugins aren't used in a private chat."}
    results = [dict(res) for _ in toks[:USE_MAX]]
    out: dict = {"plugins": results}
    if len(results) == 1:
        out["plugin"] = results[0]
    return out


def my_plugins(name: str = "") -> object:
    """Reading tool (the integrator wraps it): with no name, the plugins Jordan has switched on (name, label, about,
    examples, what each needs); with a name, that plugin's text as it would be for an @ mention. Never changes anything."""
    ensure_loaded()
    if isinstance(name, str) and name.strip():
        got = bundle_text(name.strip().lstrip("@").lower())
        if got.get("ok"):
            return got
        return dict(NOT_AVAILABLE_REPLY)
    out = []
    for n in sorted(_PLUGINS):
        if _switch_on(n):
            v = plugin_view(n)
            if v:
                out.append({"name": v["name"], "label": v["label"], "about": v["about"], "needs": v["needs"],
                            "examples": v["examples"]})
    for rec in _own_live():
        if rec["on"] and rec["name"] not in _PLUGINS:
            view = _own_view(rec)
            out.append({key: view[key] for key in ("name", "label", "about", "needs", "examples")})
    return out
