"""Short-lived, local evidence for Layer 7 check-ins."""
import json
import os
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import rivia_toggles as toggles

DB = "checkin_proof.db"
KEEP_S = 14 * 86400
NY = ZoneInfo("America/New_York")
NO_RECORD = {"ok": True, "found": False, "say": "I have no saved evidence for that check-in."}
WORD_NOTE = ("The word scores are a word list's reading. They can't tell me how you feel. "
             "The check-in's tone measurement may also include the separate Flash read and a mood adjustment.")
PROOF_REQUEST = re.compile(r"\blike\s+what\s*(?:[?!,.]|exactly\b|$)", re.IGNORECASE)

SCHEMA = """
create table if not exists messages (
    message_id text primary key, at real not null, text_hash text not null,
    text text not null, matches text not null
);
create index if not exists messages_at on messages(at);
create table if not exists checkins (
    source_id text primary key, expires real not null, summary text not null, contributors text not null
);
"""


def is_private(body):
    return any(k.lower().startswith("priv") and v is not False for k, v in body.items() if isinstance(k, str))


def _path(body_db):
    filename = body_db.execute("pragma database_list").fetchone()[2]
    return Path(filename).absolute().with_name(DB) if filename else None


@contextmanager
def _open(path, now, *, create=False):
    if path is None or (not create and not path.is_file()):
        yield None
        return
    if create:
        os.close(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600))
    db = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)
    try:
        db.execute("pragma secure_delete = on")
        db.executescript(SCHEMA)
        with db:
            db.execute("delete from messages where at <= ?", (now - KEEP_S,))
            db.execute("delete from checkins where expires <= ?", (now,))
            yield db
    finally:
        db.close()


def keep_message(body_db, mid, at, digest, text, matches, now, reading_cutoff):
    """Keep only eligible copies. An ineligible edit also removes the previous wording."""
    from rivia_import import is_secret

    eligible = matches is not None and at >= reading_cutoff and at > now - KEEP_S and not is_secret(text)
    with _open(_path(body_db), now, create=eligible) as db:
        if db is None:
            return
        db.execute("delete from messages where at < ?", (reading_cutoff,))
        db.execute("delete from checkins where expires < ?", (reading_cutoff + KEEP_S,))
        current = body_db.execute("select text_hash from reading_messages where message_id = ?", (mid,)).fetchone()
        if current is not None and current[0] != digest:
            return  # Another copy won the race to update this id.
        db.execute("delete from messages where message_id = ?", (mid,))
        if eligible and current is not None and toggles.runs("l7.8"):
            db.execute("insert into messages values (?, ?, ?, ?, ?)", (mid, at, digest, text, json.dumps(matches)))


def keep_checkin(body_db, source_id, now, summary, measured):
    """Freeze the values the check-in used. Keep references to the exact copies it measured."""
    if not toggles.runs("l7.8"):
        return
    with _open(_path(body_db), now, create=True) as db:
        if db is None or not toggles.runs("l7.8"):
            return
        contributors = []
        for msg, measured_value in measured:
            mid = msg["message_id"]
            saved = db.execute("select at, text_hash from messages where message_id = ?", (mid,)).fetchone()
            digest = saved[1] if saved == (msg["at"], msg.get("text_hash")) else None
            counts = {"value": measured_value}
            if summary["measure"] == "terse":
                counts["word_count"] = msg["words"]
            contributors.append((mid, msg["at"], digest, counts))
        expires = min(c[1] for c in contributors) + KEEP_S
        if expires > now:
            db.execute("insert or ignore into checkins values (?, ?, ?, ?)",
                       (source_id, expires, json.dumps(summary), json.dumps(contributors)))


def wipe(now):
    from rivia_store import db_path

    with _open(Path(db_path("checkin_proof")).absolute(), now) as db:
        if db is not None:
            db.execute("delete from messages")
            db.execute("delete from checkins")


def evidence(body_db, source_ids, now):
    """Read the first unexpired check-in in queue priority order."""
    try:
        with _open(_path(body_db), now) as db:
            if db is None or not toggles.runs("l7.8"):
                return dict(NO_RECORD)
            for source_id in source_ids:
                saved = db.execute("select summary, contributors from checkins where source_id = ?", (source_id,)).fetchone()
                if saved is not None:
                    break
            else:
                return dict(NO_RECORD)
            summary, refs = map(json.loads, saved)
            messages = []
            axis = {"valence": "v", "arousal": "a"}.get(summary["measure"])
            base = 0 if summary["usual"] is None else summary["usual"]
            sign = 1 if summary["direction"] == "up" else -1
            for mid, at, digest, counts in refs:
                current = body_db.execute("select at, text_hash from reading_messages where message_id = ?", (mid,)).fetchone()
                if current is None or current[0] != at or (digest is not None and current[1] != digest):
                    return dict(NO_RECORD)
                message = {"at": at, "time": datetime.fromtimestamp(at, NY).isoformat(),
                           "sentence": None, **counts, "words": []}
                if digest is not None:
                    row = db.execute("select text, matches from messages where message_id = ? and at = ? and text_hash = ?",
                                     (mid, at, digest)).fetchone()
                    if row is None:
                        return dict(NO_RECORD)
                    if not PROOF_REQUEST.search(row[0]):
                        message["sentence"] = row[0]
                        message["words"] = [match for match in json.loads(row[1])
                                            if axis and sign * (match[axis] - base) > 0]
                if message["sentence"] is None:
                    message["wording"] = "not saved" if digest is None else "proof request"
                messages.append(message)
            return {"ok": True, "found": True, **summary, "message_count": len(messages),
                    "messages": messages, "note": WORD_NOTE}
    except (OSError, sqlite3.Error, ValueError):
        return dict(NO_RECORD)
