# rivia_connector_settings.py (core): per-connector remember and acting-tool unlock settings stored outside connector folders.
#
#   ~/rivia/<FILE_NAME>   {"version": 1, "connectors": {"<name>": {"remember": "none"|"note"|"details", "unlocked": [...]}}}
#   ~/rivia/<LOG_NAME>    one JSON line per change: who, connector, old, new, when, optional note
#
# Rules:
#   - Default for a connector's remember is its manifest's remember_default ("none" | "note" | "details").
#   - Default for a connector's unlocked list is empty ([]), so every acting tool starts locked until a level-up.
#   - Writes only with door "app_button", atomically (temp file, fsync, os.replace, dir fsync).
#   - Unknown connector names in the settings file are preserved untouched on every read and write
#     (same reset-trap protection as rivia_toggles).
#   - Top-level ~/rivia/*.json(l) are automatically included in rivia-code.tar.gz under state/.
#   - Standard library only at import time (plus rivia_connector_compat).
import json
import os
import re
import tempfile
import threading
import time

import rivia_connector_compat as compat

VERSION = 1
FILE_NAME = compat.SETTINGS_FILE_NAME
LOG_NAME = compat.SETTINGS_LOG_NAME
WRITE_DOORS = ("app_button",)
REMEMBER_VALUES = ("none", "note", "details")
NOTE_MAX = 200
# Single shared connector name rule used across core modules.
CONNECTOR_NAME_RE = re.compile(r"^[a-z0-9_]{2,24}$")
TOOL_NAME_RE = re.compile(r"^[a-z0-9_]{3,64}$")

_LOCK = threading.Lock()


class ConnectorSettingsError(Exception):
    def __init__(self, code, msg, status=400):
        super().__init__(msg)
        self.code = code
        self.status = status


def rivia_dir():
    return os.path.expanduser(os.environ.get("RIVIA_DIR", "~/rivia"))


def path():
    return os.path.join(rivia_dir(), FILE_NAME)


def log_path():
    return os.path.join(rivia_dir(), LOG_NAME)


def _read_file():
    """Return (connectors_dict, problem_or_None, broken_bool).

    Preserves every entry in raw['connectors'] (or legacy key), including connectors not currently loaded.
    """
    try:
        with open(path(), encoding="utf-8") as fh:
            raw = json.load(fh)
    except FileNotFoundError:
        return {}, None, False
    except (OSError, ValueError) as e:
        return {}, "the connector settings file can't be read (%s); using defaults" % type(e).__name__, True
    if not isinstance(raw, dict) or raw.get("version") != VERSION:
        return {}, "the connector settings file isn't in the right shape; using defaults", True
    parsed = compat.read_settings_map(raw)
    if parsed is None:
        return {}, "the connector settings file isn't in the right shape; using defaults", True
    return parsed, None, False


def _atomic_write(obj):
    """Unique temp file in the same folder, fsync, os.replace, then fsync the folder."""
    folder = rivia_dir()
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".connector_settings.", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(obj, fh, indent=2, sort_keys=True)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path())
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    try:
        dfd = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    except OSError:
        pass


def _append_log(row):
    os.makedirs(rivia_dir(), exist_ok=True)
    with open(log_path(), "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, sort_keys=True) + "\n")
        fh.flush()
        os.fsync(fh.fileno())


def _clean_note(note):
    if note is None:
        return None
    if not isinstance(note, str):
        raise ConnectorSettingsError("bad_request", "note must be text")
    note = note.strip()
    if len(note) > NOTE_MAX:
        raise ConnectorSettingsError("bad_request", "note is longer than %d characters" % NOTE_MAX)
    return note or None


def all_settings():
    """Return a copy of the saved connectors map ({name: {...}}). Never raises."""
    try:
        connectors_map, _problem, _broken = _read_file()
        return connectors_map
    except Exception:  # noqa: BLE001
        return {}


def get_remember(connector_name, default="none"):
    """Effective remember setting ('none' | 'note' | 'details') for connector_name. Never raises."""
    fallback = default if default in REMEMBER_VALUES else "none"
    try:
        if not isinstance(connector_name, str) or not connector_name:
            return fallback
        connectors_map, _problem, _broken = _read_file()
        entry = connectors_map.get(connector_name)
        if isinstance(entry, dict) and entry.get("remember") in REMEMBER_VALUES:
            return entry["remember"]
        return fallback
    except Exception:  # noqa: BLE001
        return fallback


def set_remember(connector_name, remember, *, door, default=None, note=None, now=None):
    """Set one connector's remember mode ('none' | 'note' | 'details'). Only door 'app_button' may write.
    Preserves unknown connector entries in the settings file."""
    now = time.time() if now is None else now
    if door not in WRITE_DOORS:
        raise ConnectorSettingsError("not_allowed", "only your app's button can change connector settings", 403)
    if not isinstance(connector_name, str) or not CONNECTOR_NAME_RE.match(connector_name):
        raise ConnectorSettingsError("bad_request", "send a valid connector name", 400)
    if not isinstance(remember, str) or remember not in REMEMBER_VALUES:
        raise ConnectorSettingsError("bad_value", "remember must be one of: none, note, details", 400)
    clean_note = _clean_note(note)

    with _LOCK:
        connectors_map, _problem, broken = _read_file()
        existing = connectors_map.get(connector_name)
        fallback = default if default in REMEMBER_VALUES else "none"
        old = existing.get("remember") if isinstance(existing, dict) and existing.get("remember") in REMEMBER_VALUES else fallback

        if isinstance(existing, dict) and existing.get("remember") == remember and not broken:
            return {"connector": connector_name, "remember": remember, "changes": []}

        new_entry = dict(existing) if isinstance(existing, dict) else {}
        new_entry["remember"] = remember
        connectors_map[connector_name] = new_entry

        _atomic_write({"version": VERSION, "connectors": connectors_map})
        change = {"what": "%s.remember" % connector_name, "old": old, "new": remember}
        row = {
            "at": int(now),
            "who": door,
            "action": "set",
            "connector": connector_name,
            "changes": [change],
            "note": clean_note,
        }
        _append_log(row)
        return {"connector": connector_name, "remember": remember, "changes": [change]}


def _clean_unlocked(raw):
    if not isinstance(raw, list):
        return []
    return sorted({t for t in raw if isinstance(t, str) and TOOL_NAME_RE.match(t)})


def get_unlocked(connector_name):
    """Sorted list of unlocked acting tool names for connector_name (default empty). Never raises."""
    try:
        if not isinstance(connector_name, str) or not connector_name:
            return []
        connectors_map, _problem, _broken = _read_file()
        entry = connectors_map.get(connector_name)
        if isinstance(entry, dict):
            return _clean_unlocked(entry.get("unlocked"))
        return []
    except Exception:  # noqa: BLE001
        return []


def is_unlocked(connector_name, tool_name):
    """True only when tool_name is listed as unlocked for connector_name. Fail-closed; never raises."""
    try:
        if not isinstance(connector_name, str) or not connector_name or not isinstance(tool_name, str) or not tool_name:
            return False
        return tool_name in get_unlocked(connector_name)
    except Exception:  # noqa: BLE001
        return False


def set_unlocked(connector_name, tool_name, unlocked, *, door, note=None, now=None):
    """Unlock or lock one acting tool for connector_name. Only door 'app_button' may write.
    Preserves unknown connector entries and other per-connector fields in the settings file."""
    now = time.time() if now is None else now
    if door not in WRITE_DOORS:
        raise ConnectorSettingsError("not_allowed", "only your app's button can change connector settings", 403)
    if not isinstance(connector_name, str) or not CONNECTOR_NAME_RE.match(connector_name):
        raise ConnectorSettingsError("bad_request", "send a valid connector name", 400)
    if not isinstance(tool_name, str) or not TOOL_NAME_RE.match(tool_name):
        raise ConnectorSettingsError("bad_request", "send a valid tool name", 400)
    if not isinstance(unlocked, bool):
        raise ConnectorSettingsError("bad_value", "unlocked must be true or false", 400)
    clean_note = _clean_note(note)

    with _LOCK:
        connectors_map, _problem, broken = _read_file()
        existing = connectors_map.get(connector_name)
        cur = _clean_unlocked(existing.get("unlocked")) if isinstance(existing, dict) else []
        was_unlocked = tool_name in cur

        if was_unlocked == unlocked and not broken:
            return {"connector": connector_name, "tool": tool_name, "unlocked": unlocked, "changes": []}

        new_list = sorted(set(cur) | {tool_name}) if unlocked else sorted(set(cur) - {tool_name})
        new_entry = dict(existing) if isinstance(existing, dict) else {}
        new_entry["unlocked"] = new_list
        connectors_map[connector_name] = new_entry

        _atomic_write({"version": VERSION, "connectors": connectors_map})
        change = {"what": "%s.%s.unlocked" % (connector_name, tool_name), "old": was_unlocked, "new": unlocked}
        row = {
            "at": int(now),
            "who": door,
            "action": "unlock" if unlocked else "lock",
            "connector": connector_name,
            "tool": tool_name,
            "changes": [change],
            "note": clean_note,
        }
        _append_log(row)
        return {"connector": connector_name, "tool": tool_name, "unlocked": unlocked, "changes": [change]}
