# rivia_apps_settings.py (core): per-app remember setting stored outside app folders.
#
#   ~/rivia/apps_settings.json        {"version": 1, "apps": {"<name>": {"remember": "none"|"note"|"details"}}}
#   ~/rivia/apps_settings_edits.jsonl one JSON line per change: who, app, old, new, when, optional note
#
# Rules:
#   - Default for an app is its manifest's remember_default ("none" | "note" | "details").
#   - Writes only with door "app_button", atomically (temp file, fsync, os.replace, dir fsync).
#   - Unknown app names in apps_settings.json are preserved untouched on every read and write
#     (same reset-trap protection as rivia_toggles).
#   - Top-level ~/rivia/*.json(l) are automatically included in rivia-code.tar.gz under state/.
#   - Standard library only at import time.
import json
import os
import re
import tempfile
import threading
import time

VERSION = 1
FILE_NAME = "apps_settings.json"
LOG_NAME = "apps_settings_edits.jsonl"
WRITE_DOORS = ("app_button",)
REMEMBER_VALUES = ("none", "note", "details")
NOTE_MAX = 200
APP_NAME_RE = re.compile(r"^[a-z0-9_]{2,24}$")

_LOCK = threading.Lock()


class AppSettingsError(Exception):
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
    """Return (apps_dict, problem_or_None, broken_bool).

    Preserves every entry in raw['apps'], including apps not currently loaded.
    """
    try:
        with open(path(), encoding="utf-8") as fh:
            raw = json.load(fh)
    except FileNotFoundError:
        return {}, None, False
    except (OSError, ValueError) as e:
        return {}, "the apps settings file can't be read (%s); using defaults" % type(e).__name__, True
    if not isinstance(raw, dict) or raw.get("version") != VERSION or not isinstance(raw.get("apps"), dict):
        return {}, "the apps settings file isn't in the right shape; using defaults", True
    out = {}
    for k, v in raw["apps"].items():
        if isinstance(k, str) and isinstance(v, dict):
            out[k] = dict(v)
    return out, None, False


def _atomic_write(obj):
    """Unique temp file in the same folder, fsync, os.replace, then fsync the folder."""
    folder = rivia_dir()
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".apps_settings.", suffix=".tmp", dir=folder)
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
        raise AppSettingsError("bad_request", "note must be text")
    note = note.strip()
    if len(note) > NOTE_MAX:
        raise AppSettingsError("bad_request", "note is longer than %d characters" % NOTE_MAX)
    return note or None


def all_settings():
    """Return a copy of the saved apps map ({name: {...}}). Never raises."""
    try:
        apps_map, _problem, _broken = _read_file()
        return apps_map
    except Exception:  # noqa: BLE001
        return {}


def get_remember(app_name, default="none"):
    """Effective remember setting ('none' | 'note' | 'details') for app_name. Never raises."""
    fallback = default if default in REMEMBER_VALUES else "none"
    try:
        if not isinstance(app_name, str) or not app_name:
            return fallback
        apps_map, _problem, _broken = _read_file()
        entry = apps_map.get(app_name)
        if isinstance(entry, dict) and entry.get("remember") in REMEMBER_VALUES:
            return entry["remember"]
        return fallback
    except Exception:  # noqa: BLE001
        return fallback


def set_remember(app_name, remember, *, door, default=None, note=None, now=None):
    """Set one app's remember mode ('none' | 'note' | 'details'). Only door 'app_button' may write.
    Preserves unknown app entries in apps_settings.json."""
    now = time.time() if now is None else now
    if door not in WRITE_DOORS:
        raise AppSettingsError("not_allowed", "only your app's button can change app settings", 403)
    if not isinstance(app_name, str) or not APP_NAME_RE.match(app_name):
        raise AppSettingsError("bad_request", "send a valid app name", 400)
    if not isinstance(remember, str) or remember not in REMEMBER_VALUES:
        raise AppSettingsError("bad_value", "remember must be one of: none, note, details", 400)
    clean_note = _clean_note(note)

    with _LOCK:
        apps_map, _problem, broken = _read_file()
        existing = apps_map.get(app_name)
        fallback = default if default in REMEMBER_VALUES else "none"
        old = existing.get("remember") if isinstance(existing, dict) and existing.get("remember") in REMEMBER_VALUES else fallback

        if isinstance(existing, dict) and existing.get("remember") == remember and not broken:
            return {"app": app_name, "remember": remember, "changes": []}

        new_entry = dict(existing) if isinstance(existing, dict) else {}
        new_entry["remember"] = remember
        apps_map[app_name] = new_entry

        _atomic_write({"version": VERSION, "apps": apps_map})
        change = {"what": "%s.remember" % app_name, "old": old, "new": remember}
        row = {
            "at": int(now),
            "who": door,
            "action": "set",
            "app": app_name,
            "changes": [change],
            "note": clean_note,
        }
        _append_log(row)
        return {"app": app_name, "remember": remember, "changes": [change]}
