# rivia_skillbook.py (core): the skillbook (Builder K1).
#
# A SKILL is written instructions only (no code, no links, no addresses, no keys) stored under
# tablet/skills/<name>/ (or $RIVIA_SKILLS_DIR/<name>/) as skill.json + skill.md.
#
# Rules:
#   - Pure code checker (never a model, never network): check_skill(folder) -> list[str].
#   - Problem messages are short plain sentences and NEVER echo a matched secret.
#   - Every valid skill registers a layer-10 switch "skill.<name>" (off by default, door app_button).
#   - Invalid skills are skipped, never crash server start, and report their problems in Hub status.
#   - Rivia sees a skill only when "skill.<name>" is ON and (if connector is set) "connector.<connector>" is ON too.
#   - Skills are reviewed, builder-written instructions, not outside text: reading them does not taint.
#   - Separate from mind/rivia_skills.py (the trust skill tree, tool modes 1-3).
import json
import os
import re
import sys

import rivia_connector_compat as compat
import rivia_paths

SKILL_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{2,40}$")
SKILL_KEYS = frozenset({
    "name",
    "label",
    "summary",
    "version",
    "connector",
    "uses_tools",
    "author",
})
LABEL_MAX = 40
SUMMARY_MAX = 160
TEXT_MAX = 6000
ALLOWED_AUTHOR = "claude-code"

NOT_AVAILABLE_REPLY = {
    "ok": False,
    "code": "not_available",
    "say": "That skill isn't switched on.",
}

_CODE_LINE_PREFIXES = (
    "import ",
    "from ",
    "def ",
    "class ",
    "curl ",
    "$ ",
    "sudo ",
    "rm ",
)

_URL_RE = re.compile(r"(?:https?://|\bwww\.)", re.IGNORECASE)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")

_COMMON_TLDS = (
    "com|org|net|edu|gov|mil|int|"
    "io|co|app|dev|ai|me|tv|gg|cc|ly|to|sh|so|fm|"
    "us|uk|ca|de|fr|jp|au|nl|se|ch|es|it|br|mx|nz|sg|hk|"
    "info|biz|xyz|site|online|cloud|page|link|tech|store|blog|news|wiki|observer"
)
_DOMAIN_RE = re.compile(
    r"(?<![A-Za-z0-9_@./-])"
    r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"\.(?:" + _COMMON_TLDS + r")"
    r"(?![A-Za-z0-9_])",
    re.IGNORECASE,
)

# Contiguous digit/separator span starting and ending with a digit (optional leading + / ( / [).
_PHONE_SPAN_RE = re.compile(r"(?<!\w)(?:\+\s*)?(?:[\(\[]\s*)?\d[\d\s\-\.\(\)\[\]]*\d(?!\w)")

_STREET_SUFFIXES = (
    "st|street|ave|avenue|rd|road|blvd|ln|lane|"
    "dr|drive|way|ct|court|pl|place|pkwy|hwy"
)
_STREET_RE = re.compile(
    r"\b\d+\s+(?:[A-Za-z0-9'\u2019-]+\s+){0,3}(?:" + _STREET_SUFFIXES + r")\b",
    re.IGNORECASE,
)

_KEY_PREFIX_RE = re.compile(r"(?:(?<![A-Za-z0-9_])(?:AIza|sk-|ghp_|xox|Bearer )|-----BEGIN)")
_KEY_RUN_RE = re.compile(r"[A-Za-z0-9_\-+/=]{24,}")
_SIX_DIGITS_RE = re.compile(r"\d{6,}")

# Loaded valid skills (by name) and Hub status records from the latest load_skills() run.
_SKILLS: dict[str, dict] = {}
_STATUS: list[dict] = []


def skills_dir() -> str:
    """Where skill folders live: $RIVIA_SKILLS_DIR or <CODE_ROOT>/skills."""
    override = os.environ.get("RIVIA_SKILLS_DIR")
    if override:
        return os.path.expanduser(override)
    return os.path.join(rivia_paths.CODE_ROOT, "skills")


def _connectors_root(connectors_root: str | None = None) -> str:
    if connectors_root is not None:
        return os.path.expanduser(connectors_root)
    import rivia_connectors as connectors
    return connectors.connectors_dir()


def _known_connectors(connectors_root: str | None = None) -> set[str]:
    """Existing connector folder names under connectors_dir() that contain manifest.json."""
    root = _connectors_root(connectors_root)
    out: set[str] = set()
    if not os.path.isdir(root):
        return out
    try:
        entries = os.listdir(root)
    except OSError:
        return out
    for entry in entries:
        if entry.startswith(".") or entry == "__pycache__":
            continue
        folder = os.path.join(root, entry)
        if not os.path.isdir(folder) or os.path.islink(folder):
            continue
        mpath = os.path.join(folder, "manifest.json")
        if os.path.isfile(mpath) and not os.path.islink(mpath):
            out.add(entry)
    return out


def _known_tools(connectors_root: str | None = None) -> set[str]:
    """Every registry built-in tool plus every tool declared in any connector manifest (switch on or off)."""
    import rivia_registry as registry

    out: set[str] = {e.name for e in registry.all_entries()}
    root = _connectors_root(connectors_root)
    if not os.path.isdir(root):
        return out
    try:
        entries = os.listdir(root)
    except OSError:
        return out
    for entry in entries:
        if entry.startswith(".") or entry == "__pycache__":
            continue
        folder = os.path.join(root, entry)
        if not os.path.isdir(folder) or os.path.islink(folder):
            continue
        mpath = os.path.join(folder, "manifest.json")
        if not os.path.isfile(mpath) or os.path.islink(mpath):
            continue
        try:
            with open(mpath, encoding="utf-8") as fh:
                raw = json.load(fh)
        except (OSError, ValueError):
            continue
        if isinstance(raw, dict) and isinstance(raw.get("tools"), list):
            for t in raw["tools"]:
                if isinstance(t, dict) and isinstance(t.get("name"), str) and t["name"].strip():
                    out.add(t["name"].strip())
    return out


def _has_phone_number(line: str) -> bool:
    for m in _PHONE_SPAN_RE.finditer(line):
        digits = sum(1 for ch in m.group(0) if ch.isdigit())
        if digits >= 7:
            return True
    return False


def _has_key_like(line: str) -> bool:
    if _KEY_PREFIX_RE.search(line):
        return True
    for m in _KEY_RUN_RE.finditer(line):
        token = m.group(0)
        if any(ch.isalpha() for ch in token) and any(ch.isdigit() for ch in token):
            return True
    return False


def _scan_banned(text: str, location_kind: str) -> list[str]:
    """Check banned content in skill.md body, label, or summary. Never echoes matched secrets."""
    problems: list[str] = []
    seen: set[str] = set()

    def _add(msg: str) -> None:
        if msg not in seen:
            seen.add(msg)
            problems.append(msg)

    for lineno, line in enumerate(text.splitlines(), start=1):
        loc = ("on line %d" % lineno) if location_kind == "body" else ("in %s" % location_kind)
        if "```" in line:
            _add("Fenced code block %s." % loc)
        if "<script" in line.lower():
            _add("Script tag %s." % loc)
        if line.lstrip().startswith(_CODE_LINE_PREFIXES):
            _add("Code-like line %s." % loc)
        if _EMAIL_RE.search(line):
            _add("Email address %s." % loc)
        line_no_email = _EMAIL_RE.sub(" ", line)
        if _URL_RE.search(line) or _DOMAIN_RE.search(line_no_email):
            _add("Link %s." % loc)
        if _has_phone_number(line):
            _add("Phone number %s." % loc)
        if _STREET_RE.search(line):
            _add("Street address %s." % loc)
        if _has_key_like(line):
            _add("Key-like string %s." % loc)
        if _SIX_DIGITS_RE.search(line):
            _add("Run of 6 or more digits %s." % loc)
    return problems


def _read_skill_files(folder: str) -> tuple[dict | None, str | None, list[str]]:
    """Read skill.json and skill.md from folder without raising. Returns (meta, text, problems)."""
    problems: list[str] = []
    if not isinstance(folder, str) or not folder or not os.path.isdir(folder):
        return None, None, ["Skill folder does not exist."]

    meta: dict | None = None
    json_path = os.path.join(folder, "skill.json")
    if not os.path.isfile(json_path) or os.path.islink(json_path):
        problems.append("Missing skill.json.")
    else:
        try:
            with open(json_path, encoding="utf-8") as fh:
                parsed = json.load(fh)
            if isinstance(parsed, dict):
                meta = parsed
            else:
                problems.append("skill.json must be a JSON object.")
        except (OSError, UnicodeDecodeError, ValueError):
            problems.append("skill.json is not valid UTF-8 JSON.")

    text: str | None = None
    md_path = os.path.join(folder, "skill.md")
    if not os.path.isfile(md_path) or os.path.islink(md_path):
        problems.append("Missing skill.md.")
    else:
        try:
            with open(md_path, encoding="utf-8") as fh:
                text = fh.read()
        except (OSError, UnicodeDecodeError):
            problems.append("skill.md could not be read as UTF-8.")

    return meta, text, problems


def check_skill(folder: str, *, connectors_root: str | None = None) -> list[str]:
    """Validate one skill folder. Returns a list of plain problem sentences ([] means ok).
    Pure code, no model, no network. Never raises and never echoes a matched secret."""
    meta, text, problems = _read_skill_files(folder)
    folder_name = os.path.basename(os.path.normpath(folder)) if isinstance(folder, str) and folder else ""

    if meta is not None:
        keys = set(meta.keys())
        missing, extra = compat.check_owner_schema_keys(keys, SKILL_KEYS)
        if missing:
            problems.append("Missing required key(s) in skill.json: %s." % ", ".join(missing))
        if extra:
            problems.append("Unknown key(s) in skill.json: %s." % ", ".join(extra))

        if "name" in meta:
            name = meta["name"]
            if not isinstance(name, str) or not SKILL_NAME_RE.match(name):
                problems.append("Skill name must match ^[a-z][a-z0-9_]{2,40}$.")
            elif folder_name and name != folder_name:
                problems.append("Skill name does not match its folder name.")

        if "label" in meta:
            label = meta["label"]
            if not isinstance(label, str) or not label.strip():
                problems.append("Skill label must be a non-empty string.")
            else:
                if len(label) > LABEL_MAX:
                    problems.append("Skill label exceeds %d characters." % LABEL_MAX)
                problems.extend(_scan_banned(label, "label"))

        if "summary" in meta:
            summary = meta["summary"]
            if not isinstance(summary, str) or not summary.strip():
                problems.append("Skill summary must be a non-empty string.")
            else:
                if len(summary) > SUMMARY_MAX:
                    problems.append("Skill summary exceeds %d characters." % SUMMARY_MAX)
                problems.extend(_scan_banned(summary, "summary"))

        if "version" in meta:
            version = meta["version"]
            if not isinstance(version, str) or not version.strip():
                problems.append("Skill version must be a non-empty string.")

        owner_present, connector, owner_err = compat.read_owner_field(meta)
        if owner_err:
            problems.append("Skill.json %s." % owner_err)
        elif owner_present and connector is not None:
            if not isinstance(connector, str) or not connector.strip():
                problems.append("Skill connector must be null or a non-empty connector name.")
            else:
                known_conns = _known_connectors(connectors_root)
                if connector not in known_conns:
                    problems.append("Unknown connector '%s' (no matching connector folder)." % connector)

        if "uses_tools" in meta:
            uses_tools = meta["uses_tools"]
            if not isinstance(uses_tools, list) or not all(isinstance(t, str) and t.strip() for t in uses_tools):
                problems.append("Skill uses_tools must be a list of non-empty tool names.")
            else:
                known = _known_tools(connectors_root)
                for tname in uses_tools:
                    if tname not in known:
                        problems.append("Unknown tool '%s' in uses_tools." % tname)

        if "author" in meta:
            author = meta["author"]
            if not isinstance(author, str) or not author.strip():
                problems.append("Skill author must be a non-empty string.")
            elif author != ALLOWED_AUTHOR:
                problems.append("Skill author must be '%s' (the builder writes skills, never Rivia)." % ALLOWED_AUTHOR)

    if text is not None:
        if not text.strip():
            problems.append("skill.md is empty.")
        else:
            if len(text) > TEXT_MAX:
                problems.append("skill.md exceeds the %d-character limit." % TEXT_MAX)
            problems.extend(_scan_banned(text, "body"))

    return problems


def _cleanup_all_skills() -> None:
    """Remove all previously loaded skills and layer-10 skill.* switches before a fresh load_skills()."""
    import rivia_toggles as toggles

    _SKILLS.clear()
    _STATUS.clear()
    skill_ids = [p["id"] for p in toggles.P if p["layer"] == 10 and p["id"].startswith("skill.")]
    for pid in skill_ids:
        toggles.remove_skill_switch(pid[len("skill."):])


def load_skills(root: str | None = None, *, connectors_root: str | None = None) -> list[dict]:
    """Discover, validate and load every skill under skills_dir(). Never raises."""
    import rivia_toggles as toggles

    _cleanup_all_skills()
    target = os.path.expanduser(root) if root is not None else skills_dir()
    if not os.path.isdir(target):
        return []
    try:
        entries = sorted(os.listdir(target))
    except OSError as e:
        print(
            "rivia: skills folder could not be read (%s); everything else keeps running." % type(e).__name__,
            file=sys.stderr,
        )
        return []

    for entry in entries:
        if entry.startswith(".") or entry == "__pycache__":
            continue
        folder = os.path.join(target, entry)
        if not os.path.isdir(folder) or os.path.islink(folder):
            continue
        try:
            problems = check_skill(folder, connectors_root=connectors_root)
            if problems:
                _STATUS.append({
                    "name": entry,
                    "label": entry,
                    "version": None,
                    "connector": None,
                    "valid": False,
                    "problems": list(problems),
                })
                print(
                    "rivia: skill %s skipped (%d problem(s)); everything else keeps running." % (entry, len(problems)),
                    file=sys.stderr,
                )
                continue

            meta, text, read_problems = _read_skill_files(folder)
            if read_problems or meta is None or text is None:
                _STATUS.append({
                    "name": entry,
                    "label": entry,
                    "version": None,
                    "connector": None,
                    "valid": False,
                    "problems": list(read_problems or ["Could not read skill files."]),
                })
                continue

            name = meta["name"]
            label = meta["label"].strip()
            summary = meta["summary"].strip()
            version = meta["version"].strip()
            _present, connector, _err = compat.read_owner_field(meta)
            uses_tools = list(meta["uses_tools"])
            author = meta["author"]

            toggles.add_skill_switch(name, label)
            _SKILLS[name] = {
                "name": name,
                "label": label,
                "summary": summary,
                "version": version,
                "connector": connector,
                "uses_tools": uses_tools,
                "author": author,
                "text": text,
            }
            _STATUS.append({
                "name": name,
                "label": label,
                "version": version,
                "connector": connector,
                "valid": True,
                "problems": [],
            })
        except Exception as e:  # noqa: BLE001
            toggles.remove_skill_switch(entry)
            _SKILLS.pop(entry, None)
            _STATUS.append({
                "name": entry,
                "label": entry,
                "version": None,
                "connector": None,
                "valid": False,
                "problems": ["Skill failed to load (%s)." % type(e).__name__],
            })
            print(
                "rivia: skill %s failed to load (%s); everything else keeps running." % (entry, type(e).__name__),
                file=sys.stderr,
            )

    return status()


def _is_visible(rec: dict, *, _visiting: frozenset[str] | None = None) -> bool:
    """True only when 'skill.<name>' is ON and (if connector is set) 'connector.<connector>' is ON with dependencies met."""
    import rivia_connectors as connectors
    import rivia_toggles as toggles

    sw = "skill.%s" % rec["name"]
    if sw not in toggles.BY_ID or not toggles.runs(sw):
        return False
    connector = rec.get("connector")
    if connector:
        conn_sw = "connector.%s" % connector
        if conn_sw not in toggles.BY_ID or not toggles.runs(conn_sw):
            return False
        if _visiting is not None and connector in _visiting:
            return False
        if not connectors.depends_met(connector, _visiting=_visiting):
            return False
    return True


def visible_skills() -> list[dict]:
    """Skills Rivia can see right now: [{name, label, summary, connector}], sorted by name."""
    out: list[dict] = []
    for name in sorted(_SKILLS):
        rec = _SKILLS[name]
        if _is_visible(rec):
            out.append({
                "name": rec["name"],
                "label": rec["label"],
                "summary": rec["summary"],
                "connector": rec["connector"],
            })
    return out


def read_visible_skill(name: str) -> dict:
    """Read one visible skill's instructions, or return the uniform not_available reply."""
    if not isinstance(name, str) or name not in _SKILLS:
        return dict(NOT_AVAILABLE_REPLY)
    rec = _SKILLS[name]
    if not _is_visible(rec):
        return dict(NOT_AVAILABLE_REPLY)
    return {
        "ok": True,
        "name": rec["name"],
        "label": rec["label"],
        "text": rec["text"],
        "uses_tools": list(rec["uses_tools"]),
    }


def status() -> list[dict]:
    """Hub status skills section: each discovered skill, live on/off, valid flag, and problems."""
    import rivia_toggles as toggles

    out: list[dict] = []
    for rec in _STATUS:
        valid = bool(rec["valid"])
        sw = "skill.%s" % rec["name"]
        is_on = bool(valid and sw in toggles.BY_ID and toggles.runs(sw))
        out.append({
            "name": rec["name"],
            "label": rec["label"],
            "version": rec["version"],
            "connector": rec["connector"],
            "valid": valid,
            "on": is_on,
            "problems": list(rec["problems"]),
        })
    return out
