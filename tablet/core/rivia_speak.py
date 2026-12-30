"""Server-side talk queue. Only the phone renders notifications and audio."""
import os
import re
import sqlite3
from contextlib import closing, nullcontext
from datetime import datetime, time

import rivia_own_plugins as own_plugins
import rivia_routines as routines
import rivia_rules as rules
import rivia_store as store
import rivia_time as rtime
import rivia_toggles as toggles
import rivia_trust as trust

DEFAULT_SETTINGS = {
    "quiet_start": "23:30",
    "quiet_end": "09:00",
    "ringer_silent_blocks": True,
    "foreground_skip_in_call": True,
    "foreground_skip_dnd": True,
}
_CLOCK = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")
NEVER_WITHOUT_JORDAN = {
    "send_as_jordan": "Sending as Jordan",
    "spend_money": "Spending money",
    "delete_data": "Deleting his data",
    "calendar_change": "Calendar changes before level-up",
    "edit_code": "Changing her code",
    "edit_settings": "Changing her settings",
    "edit_rules": "Changing her rules",
    "edit_mood": "Changing her mood",
}

SCHEMA = """
create table if not exists talk_queue(
    id integer primary key,
    created real not null,
    topic text not null check(length(topic) between 1 and 120),
    why text not null check(length(why) <= 200),
    source text not null check(source in ('routine','goal','checkin','reminder')),
    source_id text not null,
    status text not null default 'waiting' check(status in ('waiting','told','dropped')),
    told_at real,
    ignored_at real,
    retried integer not null default 0,
    untrusted integer not null default 0
)
"""


def _settings(db):
    keys = tuple("speak_" + key for key in DEFAULT_SETTINGS)
    placeholders = ", ".join("?" for _ in keys)
    values = dict(db.execute(f"select key, value from meta where key in ({placeholders})", keys))
    settings = DEFAULT_SETTINGS.copy()
    for key, default in DEFAULT_SETTINGS.items():
        stored = values.get("speak_" + key)
        if stored is not None:
            settings[key] = stored == "True" if isinstance(default, bool) else stored
    return settings


def get_settings():
    db = routines._open_ro()
    if db is None:
        return DEFAULT_SETTINGS.copy()
    with closing(db):
        return _settings(db)


def update_settings(changes):
    if not isinstance(changes, dict) or changes.keys() - DEFAULT_SETTINGS.keys():
        raise ValueError("send Speaking up settings only: " + ", ".join(DEFAULT_SETTINGS))
    for key, value in changes.items():
        if isinstance(DEFAULT_SETTINGS[key], bool):
            if type(value) is not bool:
                raise ValueError(f"{key} must be true or false")
        elif not isinstance(value, str) or not _CLOCK.fullmatch(value):
            raise ValueError(f"{key} must be HH:MM")
    if not changes:
        return get_settings()
    with closing(routines._open_rw()) as db, db:
        db.execute("begin immediate")
        for key, value in changes.items():
            store.set_meta(db, "speak_" + key, value)
        return _settings(db)


def enqueue(topic, why, source, source_id, *, now=None, con=None, untrusted=False, once=False, legacy_slot_id=None,
            legacy_slot_at=None):
    """Join the note writer's transaction when present. once=True: the queue itself refuses a second item with the
    same source and source id (one insert-if-absent, so two processes or a retry can never add it twice, whatever its
    status now); it then returns None. A legacy slot id identifies the same due time within the scheduled minute."""
    if source not in ("routine", "goal", "checkin", "reminder"):
        raise ValueError("invalid talk source")
    if type(source_id) not in (str, int) or not str(source_id).strip():
        raise ValueError("a source and source id are required")
    if not isinstance(topic, str) or not topic.strip() or not isinstance(why, str) or not why.strip():
        raise ValueError("invalid topic or reason")
    values = (routines._now(now), topic.strip()[:120], why.strip()[:200], source, source_id, untrusted)
    with nullcontext(con) if con is not None else closing(routines._open_rw()) as db:
        db.execute(SCHEMA)
        if once:
            ts = values[0] if legacy_slot_at is None else legacy_slot_at
            minute_start = ts - ts % 60
            cur = db.execute(
                "insert into talk_queue(created,topic,why,source,source_id,untrusted) "
                "select ?,?,?,?,?,? where not exists (select 1 from talk_queue where source=? and "
                "(source_id=? or (source_id=? and created>=? and created<?)))",
                values + (source, source_id, legacy_slot_id, minute_start, minute_start + 60))
            return cur.lastrowid if cur.rowcount == 1 else None
        return db.execute(
            "insert into talk_queue(created,topic,why,source,source_id,untrusted) values(?,?,?,?,?,?)",
            values,
        ).lastrowid


def speaking_enabled():
    """True when proactive speech is switched on and the kill switch is off."""
    return bool(toggles.runs("speak.on_own") and not trust.kill_state()["killed"])


def _presence_sensing_on():
    try:
        return bool(toggles.runs("ctx") and toggles.runs("ctx.presence"))
    except toggles.ToggleError:
        return False


def _raw_summary():
    db = routines._open_ro()
    if db is None:
        return 0, 0
    with closing(db):
        if not db.execute("select 1 from sqlite_master where type='table' and name='talk_queue'").fetchone():
            return 0, 0
        return db.execute(
            "select count(*) - count(ignored_at), count(ignored_at) from talk_queue where status='waiting'"
        ).fetchone()


def _switched_off(source, source_id):
    """A check-in question goes when its switch does (rivia_reading). Agent-job lines have the same source and stay."""
    if source != "checkin":
        return False
    import rivia_reading as reading
    return reading.switched_off(source_id)


def _is_plugin_routine(row):
    return row["source"] == "routine" and isinstance(row["source_id"], str) and row["source_id"].startswith("plugin:")


def _plugin_routine(row):
    parts = row["source_id"].split(":")
    if len(parts) != 4:
        return None
    _, name, number, _day = parts
    for plugin in own_plugins.live_plugins(name):
        if plugin["on"] and row["created"] >= plugin.get("routines_enabled_at", row["created"]):
            for item in plugin["items"]:
                if item["type"] == "routine" and str(item["id"]) == number and item["text"][:120] == row["topic"]:
                    return plugin, item
    return None


def forgotten():
    """What he asked her to forget today (rivia_memory.forgotten, read from the day log). What carries it isn't brought up
    either. Nothing is dropped or deleted for it, so his "remember" brings it back."""
    import rivia_memory as memory
    if not os.path.exists(store.db_path(memory.TODAY)):
        return memory.Forgotten()
    with closing(memory.today_open()) as con:
        return memory.forgotten(con)


def _followup(source, source_id):
    return source == "reminder" and isinstance(source_id, str) and source_id.startswith("followup:")


def _summary(now=None):
    """Return (fresh, held) counts for deliverable items, honoring switches, current plugin topics and forgotten text."""
    db = routines._open_ro()
    if db is None:
        return 0, 0
    with closing(db):
        if not db.execute("select 1 from sqlite_master where type='table' and name='talk_queue'").fetchone():
            return 0, 0
        fields = ("id", "created", "source", "source_id", "ignored_at", "topic", "why")
        rows = [dict(zip(fields, r)) for r in db.execute(
            "select %s from talk_queue where status='waiting' order by id" % ", ".join(fields))]
        rows = [r for r in rows if not _switched_off(r["source"], r["source_id"])]
        if not rows:
            return 0, 0
        gone = forgotten()
        ts = routines._now(now)
        import rivia_followups as followups
        _whole_notes(db, rows)   # judged by all of it, as in read_waiting
        fresh = held = 0
        for r in rows:
            if _followup(r["source"], r["source_id"]):
                if not followups.waiting_deliverable(db, r["source_id"], ts, gone):
                    continue
            elif _is_plugin_routine(r):
                try:
                    found = _plugin_routine(r)
                except own_plugins.PluginError:
                    continue
                if found is None or gone.hides(f'{found[1]["text"]} {r["why"]}'):
                    continue
            elif gone.hides("%s %s" % (r["topic"], r["why"])):
                continue
            if r["ignored_at"] is None:
                fresh += 1
            else:
                held += 1
        return fresh, held


def has_waiting(*, source=None, source_id=None, con=None):
    """True when at least one waiting row in talk_queue matches the given source/source_id."""
    if con is None:
        db = routines._open_ro()
        if db is None:
            return False
    else:
        db = con
    with nullcontext(con) if con is not None else closing(db):
        if not db.execute("select 1 from sqlite_master where type='table' and name='talk_queue'").fetchone():
            return False
        clauses = ["status='waiting'"]
        params = []
        if source is not None:
            clauses.append("source=?")
            params.append(source)
        if source_id is not None:
            clauses.append("source_id=?")
            params.append(str(source_id))
        row = db.execute(
            "select 1 from talk_queue where " + " and ".join(clauses) + " limit 1",
            params,
        ).fetchone()
        return row is not None


def item_states(source):
    """{source_id: (status, told_at)} of one source's talk items, so whoever queued an item can see whether it was ever
    really told. Reads only; {} when there's no queue yet (never creates routines.db)."""
    db = routines._open_ro()
    if db is None:
        return {}
    with closing(db):
        if not db.execute("select 1 from sqlite_master where type='table' and name='talk_queue'").fetchone():
            return {}
        return {sid: (status, told_at) for sid, status, told_at in db.execute(
            "select source_id, status, told_at from talk_queue where source=? order by id", (source,))}


def drop_waiting(*, source=None, source_id=None, source_ids=None, con=None):
    """Mark matching waiting talk_queue rows as 'dropped'. Returns rowcount without creating routines.db."""
    if source is None and source_id is None and source_ids is None:
        raise ValueError("specify source, source_id, or source_ids")
    if source_id is not None and source_ids is not None:
        raise ValueError("send source_id or source_ids, not both")
    ids = None
    if source_ids is not None:
        ids = [str(x) for x in source_ids if str(x).strip()]
        if not ids:
            return 0
    if con is None:
        ro = routines._open_ro()
        if ro is None:
            return 0
        ro.close()
    with nullcontext(con) if con is not None else closing(routines._open_rw()) as db:
        if not db.execute("select 1 from sqlite_master where type='table' and name='talk_queue'").fetchone():
            return 0
        if ids is not None:
            total = 0
            for i in range(0, len(ids), 500):
                chunk = ids[i:i + 500]
                placeholders = ",".join("?" for _ in chunk)
                clauses = ["status='waiting'", f"source_id in ({placeholders})"]
                params = list(chunk)
                if source is not None:
                    clauses.append("source=?")
                    params.append(source)
                total += db.execute(
                    "update talk_queue set status='dropped' where " + " and ".join(clauses),
                    params,
                ).rowcount
            return total
        clauses = ["status='waiting'"]
        params = []
        if source is not None:
            clauses.append("source=?")
            params.append(source)
        if source_id is not None:
            clauses.append("source_id=?")
            params.append(str(source_id))
        return db.execute(
            "update talk_queue set status='dropped' where " + " and ".join(clauses),
            params,
        ).rowcount


def acknowledge(action, ids, *, now=None):
    if action not in ("ignored", "asked", "told") or not isinstance(ids, list) or not ids or any(
        type(i) is not int or not 0 < i < 2**63 for i in ids
    ):
        raise ValueError("invalid action or ids")
    if not any(_raw_summary()):
        return 0
    placeholders = ",".join("?" for _ in ids)
    with closing(routines._open_rw()) as db, db:
        has_fu_table = (
            action == "told"
            and db.execute("select 1 from sqlite_master where type='table' and name='followups'").fetchone()
            is not None
        )
        if has_fu_table:
            import rivia_followups as followups
            followups._ensure_tables(db)
        db.execute("begin immediate")
        ts = routines._now(now)
        if action == "told":
            db.row_factory = sqlite3.Row
            matched = [dict(r) for r in db.execute(
                f"select id,created,topic,why,source,source_id,untrusted from talk_queue "
                f"where status='waiting' and id in ({placeholders}) order by id",
                ids,
            )]
            if not matched:
                return 0
            if has_fu_table and any(
                r["source"] == "reminder" and isinstance(r["source_id"], str)
                and r["source_id"].startswith("followup:")
                for r in matched
            ):
                import rivia_followups as followups
                followups.deliver_waiting(db, matched, ts)
            else:
                db.execute(
                    f"update talk_queue set status='told', told_at=? where status='waiting' and id in ({placeholders})",
                    (ts, *ids),
                )
            return len(matched)
        timestamp = None if action == "asked" else ts
        return db.execute(
            f"update talk_queue set ignored_at=? where status='waiting' and id in ({placeholders})",
            (timestamp, *ids),
        ).rowcount


def _whole_notes(db, rows):
    """A routine's note waits in the queue with its first 120 characters. She gets all of it. Returns the notes' ids."""
    ids = {}
    for row in rows:
        if row["source"] in ("routine", "goal") and str(row["source_id"]).isdigit():
            note = db.execute("select text from notes where id=?", (int(row["source_id"]),)).fetchone()
            if note is not None and note[0].strip()[:120] == row["topic"]:
                row["topic"] = note[0]
                ids[row["id"]] = int(row["source_id"])
    return ids


def read_waiting(*, now=None):
    if routines.in_practice_mode() or rules.current_origin() != "chat" or not speaking_enabled():
        return []
    if not any(_raw_summary()):
        return []
    gone = forgotten()
    with closing(routines._open_rw()) as db, db:
        has_fu_table = (
            db.execute("select 1 from sqlite_master where type='table' and name='followups'").fetchone() is not None
        )
        if has_fu_table:
            import rivia_followups as followups
            followups._ensure_tables(db)
        db.execute("begin immediate")
        if not speaking_enabled():
            return []
        ts = routines._now(now)
        db.row_factory = sqlite3.Row
        raw_rows = [dict(row) for row in db.execute(
            "select id,created,topic,why,source,source_id,untrusted,ignored_at from talk_queue "
            "where status='waiting' order by id"
        )]
        notes = _whole_notes(db, raw_rows)
        # What he asked her to forget stays waiting (a follow-up is checked by its own text, in deliver_waiting).
        readable, stale_plugins, off_checkins = [], [], []
        for row in raw_rows:
            held = row.pop("ignored_at") is not None
            if _is_plugin_routine(row):
                import rivia_plugins as plugins

                try:
                    found = _plugin_routine(row)
                except own_plugins.PluginError:
                    continue
                if found is None:
                    stale_plugins.append(row["source_id"])
                    continue
                plugin, item = found
                if held or gone.hides(f'{item["text"]} {row["why"]}'):
                    continue
                block = plugins.own_text(plugin)
                row.update(topic=item["text"], plugin=plugin["name"],
                           plugin_text=block["text"] if block["ok"] else block["reason"])
            elif held:
                continue
            elif _switched_off(row["source"], row["source_id"]):
                off_checkins.append(row["source_id"])
                continue
            elif not _followup(row["source"], row["source_id"]) and gone.hides("%s %s" % (row["topic"], row["why"])):
                continue
            readable.append(row)
        drop_waiting(source="routine", source_ids=stale_plugins, con=db)
        drop_waiting(source="checkin", source_ids=off_checkins, con=db)
        raw_rows = readable
        if not raw_rows:
            return []
        if has_fu_table and any(
            r["source"] == "reminder" and isinstance(r["source_id"], str)
            and r["source_id"].startswith("followup:")
            for r in raw_rows
        ):
            import rivia_followups as followups
            rows = followups.deliver_waiting(db, raw_rows, ts, gone)
        else:
            db.executemany("update talk_queue set status='told', told_at=? where id=?", [(ts, r["id"]) for r in raw_rows])
            rows = raw_rows
        # Told now, so it doesn't wait a second time among her routine notes.
        db.executemany("update notes set status='seen', seen_at=? where id=? and status='waiting'",
                       [(ts, notes[row["id"]]) for row in rows if row["id"] in notes])
        if any(row["untrusted"] for row in rows):
            import rivia_taint
            rivia_taint.mark("routine_note", now=routines._taint_now(now))
        return rows


def _driving(ts):
    """True when the phone's motion reading says he's in a vehicle (rivia_context, ctx.motion). False on any problem
    or when sensing is off; a missing reading never blocks speaking up."""
    try:
        import rivia_context
        motion = (rivia_context.current(ts) or {}).get("motion") or {}
        return motion.get("type") == "in_vehicle"
    except Exception:  # noqa: BLE001
        return False


def may_speak(now=None, *, action="my_talk_queue", preview=False, counts=None):
    """Check context without changing the queue. counts: _summary's answer, when the caller has it already."""
    if action in NEVER_WITHOUT_JORDAN:
        return {"mode": "wait", "why": NEVER_WITHOUT_JORDAN[action] + " requires Jordan"}
    if action != "my_talk_queue":
        return {"mode": "wait", "why": "unknown action"}
    if not speaking_enabled():
        return {"mode": "wait", "why": "switched off"}
    ts = routines._now(now)
    local = datetime.fromtimestamp(ts, rtime.TZ).time()
    settings = get_settings()
    start = time.fromisoformat(settings["quiet_start"])
    end = time.fromisoformat(settings["quiet_end"])
    quiet = start <= local < end if start <= end else local >= start or local < end
    if quiet:
        return {"mode": "wait", "why": "quiet hours"}
    fresh, held = counts or _summary(ts)
    if held and not fresh:
        return {"mode": "wait", "why": "ignored"}
    p = routines.get_presence(now=ts)
    if not p:
        return {"mode": "wait", "why": "unavailable"}
    foreground = p.get("app_open", False)
    if (
        (p.get("in_call") and (not foreground or settings["foreground_skip_in_call"]))
        or (p.get("dnd") and (not foreground or settings["foreground_skip_dnd"]))
    ):
        return {"mode": "wait", "why": "unavailable"}
    try:
        result = rules.evaluate([{"tool": action}], now=ts, origin="proactive")
    except Exception:
        return {"mode": "wait", "why": "rules unavailable"}
    if not result["allowed"] or result.get("needs_confirm"):
        return {"mode": "wait", "why": "hard rule"}
    if _driving(ts):
        # S5 (Dec 19): while he's driving nothing may need his eyes or a tap: no notification. She may speak only
        # through headphones or car audio; otherwise the topic waits until he stops.
        if p.get("headphones") or p.get("audio_on"):
            return {"mode": "speak", "why": "driving, headphones or car audio"}
        return {"mode": "wait", "why": "driving"}
    if p.get("quiet_place"):
        return {"mode": "notify", "why": "quiet place"}
    if not p.get("headphones") or (settings["ringer_silent_blocks"] and p.get("ringer_silent")):
        return {"mode": "notify", "why": "silent or no headphones"}
    return {"mode": "speak", "why": "headphones"}


def context(*, preview=False, now=None):
    ts = routines._now(now)
    if not preview and not _presence_sensing_on():
        try:
            import rivia_followups as followups
            followups.on_turn_open(now=now)
        except Exception:  # noqa: BLE001
            pass
    if not speaking_enabled():
        return {"waiting": 0, "held": 0, "mode": "wait"}
    waiting, held = _summary(ts)
    mode = may_speak(ts, preview=preview, counts=(waiting, held))["mode"] if waiting or held else "wait"
    return {"waiting": waiting, "held": held, "mode": mode}
