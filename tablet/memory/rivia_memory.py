# rivia_memory.py: the memory suite's databases and the day log (Memory spec M1, Dec 3 2026).
#
# Spec: "Rivia Memory Suite: Dream Mode Build Spec" (Claude Doc 49e1891f-3062-40e8-a041-c6e2fb0ea6f6), approved by
# Jordan Dec 3 ("Yes"). His decisions: keep raw messages for one day, a 3-night safety copy, no glasses transcripts
# yet, no off-limit topics, the dream on a set schedule (03:30 New York time).
#
#   ~/rivia/today.db         the day log: his typed messages and her replies, raw, with full-text search (FTS5).
#                            Cleared by the nightly dream (M4). Never backed up to Drive (rivia_gcal leaves it out).
#   ~/rivia/dream_archive/   one sealed copy per cleared day, kept 3 nights (M4). Never backed up to Drive.
#   ~/rivia/memory.db        long-term memory: memories, the question queue, dream reports, a change log. Facts in
#                            her own words only, never his raw messages. Backed up like every other DB.
#   ~/rivia/images/          Dec 6 (Jordan: "Let's give rivia the ability you see my screen and images"; photos:
#                            "Keep everywhere"): each photo or screen capture he sends, as YYYY-MM-DD/<sha256>.jpg,
#                            with an 'image' row in the day log. Kept (the dream doesn't clear it); backed up to Drive.
#
# Rules:
#   - The raw-text rule here replaces "Don't store Jordan's message text" for memory only. Every other part of
#     Rivia keeps the old rule. Nothing in this module prints, logs or returns his text except search() to Rivia.
#   - Logging never breaks the words copy: log_words() never raises, and the route's answer doesn't change.
#   - Layer 9's switch (l9, env master off RIVIA_MEMORY_LOG) is checked on every write. Off pauses logging; nothing
#     here clears a table except the dream's own clearing (M4).
#   - Standard library only.
import functools
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
import unicodedata
from zoneinfo import ZoneInfo

import rivia_store as store

TZ = ZoneInfo("America/New_York")   # Jordan's day

TODAY = "today"
MEMORY = "memory"
ARCHIVE_DIR = "dream_archive"
TEXT_MAX = 4000            # his messages (rivia_satisfaction.WORDS_MAX)
REPLY_MAX = 6000           # her replies (the reply copy sends up to 6,000; the words copy cuts hers to 1,500)
TOOL_MAX = 2000            # app tool rows (Apps part 2)
HEAD = 200                 # her reply's first characters, to spot a cut copy of a reply already logged
ID_MAX = 80
SEARCH_MAX = 5
IMAGES_DIR = "images"
IMAGE_MAX = 4 * 1024 * 1024    # the app sends JPEGs of at most 1600 px a side (a few hundred KB); this is the ceiling
IMAGE_TEXT = "Jordan sent a photo."
NOTIFICATION_REPLY_NOTE = "[her reply after reading your notifications; text not kept]"
WEB_REPLY_NOTE = "[answered with a web search]"

TODAY_SCHEMA = """
create table if not exists events(
  id integer primary key,
  at real not null,              -- when it was said (the app's time when trusted, else the tablet's)
  day text not null,             -- New York day, YYYY-MM-DD
  kind text not null,            -- 'message' (his), 'reply' (hers), 'line' (the mood/style line her reply got),
                                 -- 'image' (a photo he sent, Dec 6) or 'tool' (an app tool she used, Apps part 2)
  chat_id text,                  -- the app's chat id, once the phone sends it (M2)
  message_id text,               -- his message's id; for a reply, its own id (M2) or 'before:<his id>'
  text text not null,
  text_hash text not null,
  head_hash text,                -- replies: hash of the first 200 characters (a cut copy matches it)
  meta text not null default '{}',   -- JSON: {"order": "remember" | "forget"} and the like
  logged_at real not null
);
create unique index if not exists events_once on events(kind, message_id) where message_id is not null;
create index if not exists events_at on events(at);
create index if not exists events_head on events(day, kind, head_hash);
create virtual table if not exists events_fts using fts5(text, content='events', content_rowid='id');
create trigger if not exists events_ai after insert on events begin
  insert into events_fts(rowid, text) values (new.id, new.text);
end;
create trigger if not exists events_ad after delete on events begin
  insert into events_fts(events_fts, rowid, text) values ('delete', old.id, old.text);
end;
create trigger if not exists events_au after update of text on events begin
  insert into events_fts(events_fts, rowid, text) values ('delete', old.id, old.text);
  insert into events_fts(rowid, text) values (new.id, new.text);
end;
"""

MEMORY_SCHEMA = """
create table if not exists memories(
  id integer primary key,
  kind text not null check (kind in ('person','fact','event','preference','lesson','self')),
  text text not null,            -- one fact in her words, never his raw message
  about text,                    -- a person, place or topic key, for grouping
  happened text,                 -- YYYY-MM-DD for events, null for lasting facts
  confidence real not null default 0.5 check (confidence between 0 and 1),
  source text not null default '[]',   -- JSON: [{"day": ..., "event_ids": [...]}], ids only
  status text not null default 'active' check (status in ('active','replaced','forgotten')),
  replaced_by integer references memories(id),
  created_at real not null,
  updated_at real not null,
  last_used real
);
create index if not exists memories_status on memories(status, kind);
create virtual table if not exists memories_fts using fts5(text, about, content='memories', content_rowid='id');
create trigger if not exists memories_ai after insert on memories begin
  insert into memories_fts(rowid, text, about) values (new.id, new.text, coalesce(new.about, ''));
end;
create trigger if not exists memories_ad after delete on memories begin
  insert into memories_fts(memories_fts, rowid, text, about) values ('delete', old.id, old.text, coalesce(old.about, ''));
end;
create trigger if not exists memories_au after update of text, about on memories begin
  insert into memories_fts(memories_fts, rowid, text, about) values ('delete', old.id, old.text, coalesce(old.about, ''));
  insert into memories_fts(rowid, text, about) values (new.id, new.text, coalesce(new.about, ''));
end;
create table if not exists questions(
  id integer primary key,
  text text not null,
  why text,
  priority integer not null default 2 check (priority between 1 and 3),
  status text not null default 'open' check (status in ('open','answered','expired','dropped')),
  shown integer not null default 0,
  created_at real not null,
  expires_at real not null,
  closed_at real
);
create table if not exists dream_reports(
  id integer primary key,
  night text not null,           -- the New York day the dream ran (YYYY-MM-DD)
  mode text not null check (mode in ('shadow','live')),
  status text not null,          -- 'ok', 'failed', 'skipped'
  model text,
  lines text not null default '[]',    -- JSON list of plain lines for Jordan
  counts text not null default '{}',
  started_at real not null,
  finished_at real
);
create table if not exists changes(
  id integer primary key,
  at real not null,
  door text not null,            -- 'dream', 'app_screen', ...
  memory_id integer,
  question_id integer,
  action text not null,
  note text
);
"""

_REMEMBER = re.compile(r"^\W*(?:hey\W+)?(?:rivia\W+)?(?:please\W+)?(?:remember|don'?t\s+forget|note\s+that)\b", re.I)
_FORGET = re.compile(r"\bforget\s+(?:that|this|it|about|what\s+i\s+said)\b", re.I)


def _log(msg):
    print("rivia memory: %s" % msg, file=sys.stderr)


def _private(path):
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def today_open():
    con = store.connect(TODAY, TODAY_SCHEMA)
    _private(store.db_path(TODAY))
    return con


def memory_open():
    con = store.connect(MEMORY, MEMORY_SCHEMA)
    _allow_self(con)
    import rivia_embed
    con.executescript(rivia_embed.SCHEMA)
    return con


def _allow_self(con):
    """Dec 4 (Jordan: "yes add both before tonight's dream"): memories gain the kind 'self', what Jordan tells Rivia
    about herself. SQLite can't change a CHECK, so a memories table made before then is rebuilt once with every row
    kept (same ids, so vectors and links still match) and its search index rebuilt. Safe to call on every open."""
    sql = (con.execute("select sql from sqlite_master where type = 'table' and name = 'memories'").fetchone() or [""])[0]
    if "'self'" in sql:
        return
    con.execute("begin immediate")
    try:
        cols = "id, kind, text, about, happened, confidence, source, status, replaced_by, created_at, updated_at, " \
               "last_used"
        con.execute("alter table memories rename to memories_before_self")
        for name in ("memories_ai", "memories_ad", "memories_au"):
            con.execute("drop trigger if exists %s" % name)
        ddl = MEMORY_SCHEMA.split("create index if not exists memories_status")[0]
        con.execute(ddl.strip().rstrip(";"))
        con.execute("insert into memories(%s) select %s from memories_before_self" % (cols, cols))
        con.execute("drop table memories_before_self")
        con.execute("commit")
    except Exception:
        con.execute("rollback")
        raise
    con.executescript(MEMORY_SCHEMA)   # indexes, triggers and the search table, as before
    con.execute("insert into memories_fts(memories_fts) values ('rebuild')")


def archive_dir():
    return os.path.join(store.rivia_dir(), ARCHIVE_DIR)


def logging_on():
    """Layer 9's switch, read at run time (OFF takes effect on the next message)."""
    try:
        import rivia_toggles as toggles
        return toggles.runs("l9")
    except Exception as e:  # noqa: BLE001
        _log("switch unreadable (%s); not logging" % type(e).__name__)
        return False


def order_in(text):
    """'remember' or 'forget' when his message gives Rivia an order about memory, else None."""
    if _FORGET.search(text):
        return "forget"
    if _REMEMBER.search(text):
        return "remember"
    return None


def _hash(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _day(at):
    from datetime import datetime
    return datetime.fromtimestamp(at, TZ).date().isoformat()


def _clean_id(v):
    return v if isinstance(v, str) and 0 < len(v) <= ID_MAX else None


def dream_upto():
    """The time up to which a live dream has already saved and closed the day log (rivia_dream.META_UPTO), or 0.0
    when no live dream has run yet. Read-only: never creates memory.db if missing."""
    try:
        path = store.db_path(MEMORY)
        if not os.path.exists(path):
            return 0.0
        con = sqlite3.connect("file:%s?mode=ro" % path, uri=True, timeout=2)
        try:
            row = con.execute("select value from meta where key = ?", ("dream_upto",)).fetchone()
            return float(row[0]) if row and row[0] else 0.0
        finally:
            con.close()
    except Exception:  # noqa: BLE001
        return 0.0


def reply_is_note_only(body, now=None):
    """True when her reply must be kept as a short note only (never her text): either the phone marked
    after_notifications=True, or the tablet's 10-minute notification taint window is active."""
    if isinstance(body, dict) and body.get("after_notifications") is True:
        return True
    try:
        import rivia_taint as taint
        return taint.notified_within(now)
    except Exception:  # noqa: BLE001
        return False


def words_reply_is_note_only(body, now=None):
    """True when her reply carried in a words copy (reply_text) must be kept as a short note only (never her text):
    either the phone marked reply_after_notifications=True (words-specific: the reply before his message followed
    a notification read), or the tablet's 10-minute notification taint window is active."""
    if isinstance(body, dict) and body.get("reply_after_notifications") is True:
        return True
    try:
        import rivia_taint as taint
        return taint.notified_within(now)
    except Exception:  # noqa: BLE001
        return False


def is_web_reply_note(text):
    """True when text is the phone's fixed web-search reply note (whole text after strip)."""
    return isinstance(text, str) and text.strip() == WEB_REPLY_NOTE


def _same_note_reply(con, day, text, at, mid, cid):
    """For a fixed reply note (notification or web search), match the words copy ('before:<his id>') and the reply
    copy (her own id) of the same reply without collapsing two distinct replies on the same day."""
    if mid is None:
        return None
    is_web = (text == WEB_REPLY_NOTE)
    if mid.startswith("before:"):
        row = con.execute(
            "select id, kind, text, message_id, meta, chat_id, at from events "
            "where day = ? and kind in ('message', 'reply') and at <= ? "
            "and (? is null or chat_id is null or chat_id = ?) order by at desc, id desc limit 1",
            (day, at, cid, cid),
        ).fetchone()
        if row and row[1] == "reply" and row[2] == text:
            if is_web or row[6] == at or (cid is not None and row[5] == cid):
                return (row[0], row[2], row[3], row[4])
        return None
    row = con.execute(
        "select id, kind, text, message_id, meta, chat_id, at from events "
        "where day = ? and kind in ('message', 'reply') and at >= ? "
        "and (? is null or chat_id is null or chat_id = ?) order by at asc, id asc limit 1",
        (day, at, cid, cid),
    ).fetchone()
    if row and row[1] == "reply" and row[2] == text and (row[3] or "").startswith("before:"):
        if is_web or row[6] == at or (cid is not None and row[5] == cid):
            return (row[0], row[2], row[3], row[4])
    return None


def add_event(con, kind, text, *, at, message_id=None, chat_id=None, meta=None, now=None):
    """One row in the day log. The same (kind, message_id) again replaces the text (an edited message). Her reply
    with the same words as one already logged today is skipped (the words copy repeats her last reply). Returns
    the row id, or None when nothing was written."""
    now = time.time() if now is None else now
    if kind not in ("message", "reply", "line", "image", "tool") or not isinstance(text, str) or not text.strip():
        return None
    cap = TEXT_MAX if kind == "message" else (TOOL_MAX if kind == "tool" else REPLY_MAX)
    text = text[:cap]
    is_web_note = (kind == "reply" and is_web_reply_note(text))
    if is_web_note:
        text = WEB_REPLY_NOTE
    is_note_reply = (kind == "reply" and (text == NOTIFICATION_REPLY_NOTE or is_web_note))
    h, day = _hash(text), _day(at)
    head = _hash(" ".join(text.split())[:HEAD]) if (kind == "reply" and not is_note_reply) else None
    mid, cid = _clean_id(message_id), _clean_id(chat_id)
    raw_meta = dict(meta) if isinstance(meta, dict) else {}
    meta = json.dumps(raw_meta, sort_keys=True)
    if kind == "reply" and cid is not None:
        backfill_chat(con, at, cid)     # before the duplicate check, so a second copy of a reply can fill it too
    if kind == "reply" and not is_note_reply:
        # Her replies reach the tablet twice: the reply copy (whole, her own id) and the words copy of his next
        # message (cut to 1,500 characters, id "before:<his id>"). Keep one row: the whole text, her own id.
        same = con.execute("select id, text, message_id, meta from events where kind = 'reply' and day = ? and "
                           "head_hash = ?", (day, head)).fetchone()
        if same:
            whole = len(text) > len(same[1])
            own_id = mid is not None and not mid.startswith("before:") and (same[2] or "").startswith("before:")
            old_meta = json.loads(same[3] or "{}") if same[3] else {}
            merged = dict(old_meta)
            for k, v in raw_meta.items():
                if k not in merged:
                    merged[k] = v
            merged_json = json.dumps(merged, sort_keys=True)
            meta_changed = merged_json != (same[3] or "{}")
            if whole or own_id or meta_changed:
                con.execute("update events set text = ?, text_hash = ?, message_id = ?, chat_id = coalesce(?, chat_id), "
                            "meta = ?, logged_at = ? where id = ?",
                            (text if whole else same[1], h if whole else _hash(same[1]),
                             mid if own_id else same[2], cid, merged_json, now, same[0]))
            elif cid is not None:
                con.execute("update events set chat_id = coalesce(chat_id, ?) where id = ?", (cid, same[0]))
            return None
    if mid is not None:
        old = con.execute("select id, text_hash, chat_id, meta from events where kind = ? and message_id = ?",
                          (kind, mid)).fetchone()
        if old:
            if kind == "reply" and old[3]:
                old_meta = json.loads(old[3] or "{}")
                merged = dict(raw_meta)
                if old_meta.get("after_untrusted") is True and "after_untrusted" not in merged:
                    merged["after_untrusted"] = True
                    if "source" in old_meta and "source" not in merged:
                        merged["source"] = old_meta["source"]
                if "channel" in old_meta and "channel" not in merged:
                    merged["channel"] = old_meta["channel"]
                meta = json.dumps(merged, sort_keys=True)
            if old[1] == h and PUT_AWAY in (old[3] or ""):        # the same words again keep their mark
                meta = json.dumps({**json.loads(meta), PUT_AWAY: json.loads(old[3])[PUT_AWAY]}, sort_keys=True)
            if old[1] == h and old[3] == meta:
                if cid is not None and old[2] is None:
                    con.execute("update events set chat_id = ? where id = ?", (cid, old[0]))
                return None
            con.execute("update events set text = ?, text_hash = ?, head_hash = ?, meta = ?, "
                        "chat_id = coalesce(?, chat_id), logged_at = ? where id = ?",
                        (text, h, head, meta, cid, now, old[0]))
            return old[0]
    if is_note_reply:
        same = _same_note_reply(con, day, text, at, mid, cid)
        if same:
            own_id = mid is not None and not mid.startswith("before:") and (same[2] or "").startswith("before:")
            old_meta = json.loads(same[3] or "{}") if same[3] else {}
            merged = dict(old_meta)
            for k, v in raw_meta.items():
                if k not in merged:
                    merged[k] = v
            merged_json = json.dumps(merged, sort_keys=True)
            meta_changed = merged_json != (same[3] or "{}")
            if own_id or meta_changed:
                con.execute("update events set message_id = ?, chat_id = coalesce(?, chat_id), "
                            "meta = ?, logged_at = ? where id = ?",
                            (mid if own_id else same[2], cid, merged_json, now, same[0]))
            elif cid is not None:
                con.execute("update events set chat_id = coalesce(chat_id, ?) where id = ?", (cid, same[0]))
            return None
    cur = con.execute("insert into events(at, day, kind, chat_id, message_id, text, text_hash, head_hash, meta, "
                      "logged_at) values (?,?,?,?,?,?,?,?,?,?)", (at, day, kind, cid, mid, text, h, head, meta, now))
    return cur.lastrowid


BACKFILL_S = 15 * 60       # a reply fills in the chat id of his message at most this long before it


def backfill_chat(con, reply_at, chat_id):
    """Dec 4 fix (Jordan: "Fix the missing chat id"): the first message of a new chat is copied before the app has
    made the chat, so it arrives without a chat id. Her reply to it carries one: give it to his message just before
    the reply, if that message has none and is at most 15 minutes older. Returns the number of rows filled (0 or 1)."""
    row = con.execute("select id, chat_id, at from events where kind = 'message' and at <= ? order by at desc, id desc "
                      "limit 1", (reply_at,)).fetchone()
    if row is None or row[1] is not None or reply_at - row[2] > BACKFILL_S:
        return 0
    return con.execute("update events set chat_id = ? where id = ? and chat_id is null", (chat_id, row[0])).rowcount


def log_words(body, now=None, con=None):
    """The words copy (POST /phone/v1/turn/words), logged to today.db when Layer 9 is on: his message, and her reply
    before it when sent. Her reply after reading notifications is stored as NOTIFICATION_REPLY_NOTE only, never her
    text (reply_after_notifications=True, or inside the tablet's notification window). His own message is unchanged.
    Never raises; returns the number of rows written (0 when off or on any problem)."""
    now = time.time() if now is None else now
    if not isinstance(body, dict) or not logging_on():
        return 0
    own = con is None
    try:
        import rivia_reading as reading
        at, reply_at = reading.when_sent(body, now)
        text, reply, mid = body.get("text"), body.get("reply_text"), body.get("message_id")
        chat = body.get("chat_id")
        upto = dream_upto()
        r_at = reply_at if reply_at is not None and reply_at <= at else at - 0.001
        want_reply = isinstance(reply, str) and bool(reply.strip()) and isinstance(mid, str) and not (upto > 0 and r_at < upto)
        want_msg = isinstance(text, str) and bool(text.strip()) and not (upto > 0 and at < upto)
        if not want_reply and not want_msg:
            return 0
        reply_meta = None
        if want_reply and words_reply_is_note_only(body, now):
            # T050 review fix: her reply also arrives here as reply_text; after notifications keep the note only.
            reply = NOTIFICATION_REPLY_NOTE
            reply_meta = {"after_untrusted": True, "source": "notification"}
        elif want_reply and is_web_reply_note(reply):
            reply = WEB_REPLY_NOTE
            reply_meta = {"after_untrusted": True, "source": "outside_text"}
        if own:
            con = today_open()
        n = 0
        con.execute("begin immediate")
        try:
            if want_reply:
                # Her reply before his message: just before it when the app didn't say when.
                if add_event(con, "reply", reply, at=r_at, message_id="before:" + mid, chat_id=chat,
                             meta=reply_meta, now=now):
                    n += 1
            if want_msg:
                order = order_in(text)
                if add_event(con, "message", text, at=at, message_id=mid, chat_id=chat,
                             meta={"order": order} if order else None, now=now):
                    n += 1
            con.execute("commit")
        except Exception:
            con.execute("rollback")
            raise
        return n
    except Exception as e:  # noqa: BLE001  (never breaks the words copy; never prints his text)
        _log("day log skipped a message (%s)" % type(e).__name__)
        return 0
    finally:
        if own and con is not None:
            con.close()


def images_dir():
    return os.path.join(store.rivia_dir(), IMAGES_DIR)


def save_image(data, message_id, chat_id=None, at_ms=None, now=None):
    """Dec 6: a photo he sent (POST /phone/v1/turn/image), kept as ~/rivia/images/<day>/<sha256>.jpg with an 'image' row
    in the day log, when Layer 9 is on. The same photo again is kept once. Returns (http status, reply); never
    raises. The reply never carries the photo."""
    now = time.time() if now is None else now
    try:
        if not logging_on():
            return 200, {"ok": True, "kept": False, "why": "the day log is off"}
        mid = _clean_id(message_id)
        if mid is None:
            return 400, {"ok": False, "code": "bad_request", "error": "send message_id (1-%d characters)" % ID_MAX}
        if not isinstance(data, (bytes, bytearray)) or not data:
            return 400, {"ok": False, "code": "bad_request", "error": "send the JPEG as the body"}
        if len(data) > IMAGE_MAX:
            return 413, {"ok": False, "code": "too_big", "error": "a photo is at most %d bytes" % IMAGE_MAX}
        if not bytes(data[:3]) == b"\xff\xd8\xff":
            return 415, {"ok": False, "code": "not_jpeg", "error": "send a JPEG"}
        import rivia_reading as reading
        trusted_at = reading.trust_ms(at_ms, now)
        at = trusted_at if trusted_at is not None else now
        sha = hashlib.sha256(bytes(data)).hexdigest()
        day = _day(at)
        folder = os.path.join(images_dir(), day)
        os.makedirs(folder, mode=0o700, exist_ok=True)
        rel = "%s/%s.jpg" % (day, sha)
        path = os.path.join(images_dir(), rel)
        new = not os.path.exists(path)
        if new:
            tmp = path + ".part"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(bytes(data))
            os.replace(tmp, path)
        upto = dream_upto()
        if not (upto > 0 and at < upto):
            con = today_open()
            try:
                add_event(con, "image", IMAGE_TEXT, at=at, message_id="image:" + sha[:64], chat_id=chat_id,
                          meta={"for": mid, "file": rel, "bytes": len(data)}, now=now)
            finally:
                con.close()
        return 200, {"ok": True, "kept": True, "new": new, "file": rel}
    except Exception as e:  # noqa: BLE001
        _log("photo not kept (%s)" % type(e).__name__)
        return 500, {"ok": False, "code": "internal", "error": type(e).__name__}


def log_line(after_id, mood, style, now=None, con=None):
    """Skill-tree redesign (Dec 4): the mood and style line her next reply was given, keyed to his message id, so
    the dream can check she followed it. Her instructions, not his words. Never raises; returns 1 when written."""
    now = time.time() if now is None else now
    text = " | ".join(x for x in (("mood: " + mood) if mood else "", ("style: " + style) if style else "") if x)
    if not text or not isinstance(after_id, str) or not after_id or not logging_on():
        return 0
    own = con is None
    try:
        if own:
            con = today_open()
        return 1 if add_event(con, "line", text, at=now, message_id="line:" + after_id[:70], now=now) else 0
    except Exception as e:  # noqa: BLE001
        _log("day log skipped a line (%s)" % type(e).__name__)
        return 0
    finally:
        if own and con is not None:
            con.close()


def log_tool(connector, tool, text, meta=None, now=None, con=None):
    """The only writer of kind='tool' rows in today.db. Checks l9 (logging_on), never raises,
    returns the number of rows written (0 or 1), and never prints tool text."""
    now = time.time() if now is None else now
    if not isinstance(connector, str) or not connector.strip() or not isinstance(tool, str) or not tool.strip():
        return 0
    if not isinstance(text, str) or not text.strip() or not logging_on():
        return 0
    own = con is None
    try:
        upto = dream_upto()
        if upto > 0 and now < upto:
            return 0
        row_meta = dict(meta) if isinstance(meta, dict) else {}
        row_meta["connector"] = connector.strip()
        row_meta["tool"] = tool.strip()
        row_meta.setdefault("remember", "note")
        if own:
            con = today_open()
        return 1 if add_event(con, "tool", text, at=now, meta=row_meta, now=now) else 0
    except Exception as e:  # noqa: BLE001
        _log("day log skipped a tool row (%s)" % type(e).__name__)
        return 0
    finally:
        if own and con is not None:
            con.close()


def log_reply(body, now=None, con=None, note_only=None):
    """Her finished reply (the app's reply copy, POST /phone/v1/turn/reply), logged to today.db when Layer 9 is on.
    Replies after reading notifications are stored as NOTIFICATION_REPLY_NOTE only, never her text.
    Never raises; returns 1 when a row was written, else 0."""
    taint_now = now
    now = time.time() if now is None else now
    if not isinstance(body, dict) or not logging_on():
        return 0
    own = con is None
    try:
        import rivia_reading as reading
        text, mid = body.get("text"), body.get("message_id")
        if not isinstance(text, str) or not text.strip() or not isinstance(mid, str):
            return 0
        at, _ = reading.when_sent({"sent_at": body.get("at")}, now)
        upto = dream_upto()
        if upto > 0 and at < upto:
            return 0
        is_note = reply_is_note_only(body, taint_now) if note_only is None else bool(note_only)
        if is_note:
            text = NOTIFICATION_REPLY_NOTE
            reply_meta = {"after_untrusted": True, "source": "notification"}
        elif is_web_reply_note(text):
            text = WEB_REPLY_NOTE
            reply_meta = {"after_untrusted": True, "source": "outside_text"}
            if body.get("channel") == "voice":
                reply_meta["channel"] = "voice"
        else:
            reply_meta = None
            try:
                import rivia_taint as taint
                info = taint.since(taint_now)
                if info is not None:
                    reply_meta = {"after_untrusted": True, "source": info["source"]}
            except Exception:  # noqa: BLE001
                pass
        if own:
            con = today_open()
        con.execute("begin immediate")
        try:
            n = 1 if add_event(con, "reply", text, at=at, message_id=mid, chat_id=body.get("chat_id"),
                               meta=reply_meta, now=now) else 0
            con.execute("commit")
        except Exception:
            con.execute("rollback")
            raise
        return n
    except Exception as e:  # noqa: BLE001  (never breaks the reply copy; never prints her text)
        _log("day log skipped a reply (%s)" % type(e).__name__)
        return 0
    finally:
        if own and con is not None:
            con.close()


_WORD = re.compile(r"[\w']+", re.UNICODE)


def fts_query(text, max_terms=12):
    """His words as a safe FTS5 query: each word quoted, OR'd, so no character in his text is ever FTS syntax."""
    words, seen = [], set()
    for w in _WORD.findall(text or ""):
        w = w.strip("'").lower()
        if len(w) < 3 or w in seen:
            continue
        seen.add(w)
        words.append('"%s"' % w.replace('"', ''))
        if len(words) >= max_terms:
            break
    return " OR ".join(words)


_STRIP_CHARS = "\t\n\x0b\x0c\r "


def search_today(con, text, limit=SEARCH_MAX, *, skip_web_note=False, prefer_chat=None):
    """Day-log rows that best match text, best first: [{id, at, kind, text}]."""
    q = fts_query(text)
    if not q:
        return []
    if skip_web_note and prefer_chat:
        rows = con.execute(
            "select e.id, e.at, e.kind, e.text from events_fts f join events e on e.id = f.rowid "
            "where events_fts match ? and e.kind in ('message','reply','tool') "
            "and not (e.kind = 'reply' and trim(e.text, ?) = ?) "
            "order by (instr(lower(e.text), lower(?)) > 0) desc, "
            # FTS5 scores are negative. A modest chat boost breaks near ties
            # without letting a common word outrank a specific match elsewhere.
            "bm25(events_fts) * case when e.chat_id=? then 1.3 else 1 end, e.at desc, e.id desc limit ?",
            (q, _STRIP_CHARS, WEB_REPLY_NOTE, text.strip(), prefer_chat, int(limit)),
        ).fetchall()
    elif skip_web_note:
        rows = con.execute(
            "select e.id, e.at, e.kind, e.text from events_fts f join events e on e.id = f.rowid "
            "where events_fts match ? and not (e.kind = 'reply' and trim(e.text, ?) = ?) "
            "order by bm25(events_fts) limit ?",
            (q, _STRIP_CHARS, WEB_REPLY_NOTE, int(limit)),
        ).fetchall()
    else:
        rows = con.execute(
            "select e.id, e.at, e.kind, e.text from events_fts f join events e on e.id = f.rowid "
            "where events_fts match ? order by bm25(events_fts) limit ?",
            (q, int(limit)),
        ).fetchall()
    return [{"id": r[0], "at": r[1], "kind": r[2], "text": r[3]} for r in rows]


def search_memories(con, text, limit=SEARCH_MAX, *, prefer_exact=False):
    """Active long-term memories that best match text, best first."""
    q = fts_query(text)
    if not q:
        return []
    order = "bm25(memories_fts)"
    params = (q, int(limit))
    if prefer_exact:
        order = "(instr(lower(m.text), lower(?)) > 0) desc, bm25(memories_fts), m.updated_at desc, m.id desc"
        params = (q, text.strip(), int(limit))
    rows = con.execute("select m.id, m.kind, m.text, m.about, m.happened from memories_fts f "
                       "join memories m on m.id = f.rowid where memories_fts match ? and m.status = 'active' "
                       "order by " + order + " limit ?", params).fetchall()
    return [{"id": r[0], "kind": r[1], "text": r[2], "about": r[3], "happened": r[4]} for r in rows]


# ---------- "forget" counts from the very next reply (T243) ----------
# The nightly run sorts out what he asked her to forget. Until then the day's own lines still hold it, and she quoted
# them. So from his "forget about X" on, her context leaves out whatever carries it: lines of today, memories, her queued
# question, a project. Worked out from the day log every time, so a restart changes nothing. Nothing is deleted, and the
# nightly run reads the whole day as before. In a doubtful case a line is left out rather than quoted. His later
# "remember" about the same thing brings it back; a passing mention doesn't.

_LEAD_IN = (r"^\W*(?:(?:ok(?:ay)?|oh|well|so|hey|rivia|please|pls|just|now|actually|sorry|no|nah|never\s?mind|and|then|but|"
            r"also|you\s+can|you\s+should|(?:can|could|would)\s+you|let'?s|i\s+said|i\s+(?:want|need)\s+you\s+to|"
            r"i'?d\s+like\s+you\s+to)\b\W*)*")
_FORGET_SAID = re.compile(_LEAD_IN + r"forget\b(.*)$", re.I | re.S)
_REMEMBER_SAID = re.compile(_LEAD_IN + r"(?:remember(?!\s+(?:when|how|the\s+time|that\s+time)\b)|don'?t\s+forget|"
                            r"do\s+not\s+forget|note\s+that|keep\s+in\s+mind|make\s+a\s+note)\b(.*)$", re.I | re.S)
# What he asks her to forget ends where a new thought starts. "the cafe, the party and the trip" is one list.
_NEW_THOUGHT = re.compile(r"[.!?;:(]|\s[-\u2013\u2014]\s|\s(?:but|because|cause|since|instead|so)\b|"
                          r",(?!\s*(?:and|or|about|the|my|our|your|his|her|their|that|this|those|these|an?)\b)", re.I)
# Words that never say what to forget (their own names are in half of what she remembers)...
_FILLER = frozenset("""jordan rivia about above after again also always anything anymore around asked back because been before being
    both came come could does doing done down each earlier else even ever every everything from gave getting give goes
    going gone have having here into just know last later least less like little made make many maybe mean mentioned
    more most much must need never none nothing once only other ours over part place please quite rather really right
    said same says saying seen should thinking trying telling asking wanting needing looking talking using since some something soon still stuff such sure take taken talk talked tell than
    thank thanks that them then there these they thing things think this those though thought told took tried under
    until upon used very want wanted wants well went were what whatever when where which while whole will with without
    wont would wouldnt yeah your yours""".split())
# ...and everyday words that say it only when nothing better is there: then a line has to carry all of them.
_EVERYDAY = frozenset("""today tomorrow yesterday tonight morning afternoon evening night noon midnight week weekend month
    year minute minutes hour hours moment time times monday tuesday wednesday thursday friday saturday sunday january
    february march april june july august september october november december black white blue green yellow orange
    purple brown pink grey gray gold silver small large huge long short good great nice best better favorite favourite
    first second third next early late idea plan plans""".split())
_TINY = frozenset("""a all am an and any are as at be but by can did do for get go got had has he her him his how i if in is
    it its let may me my no not now of off ok on one or our out own say see she so the to too two up us was way we who why
    yes yet you am pm via per""".split())


_PLAIN = re.compile(r"[^\W_]+(?:'[^\W_]+)*")


def _plain_words(text):
    t = (text or "").replace("\u2019", "'").lower()
    if not t.isascii():
        t = "".join(c for c in unicodedata.normalize("NFKD", t).lower() if not unicodedata.combining(c))
    return [re.sub(r"'s$|'", "", w) if "'" in w else w for w in _PLAIN.findall(t)]


@functools.lru_cache(maxsize=8192)
def _root(word):
    """One word in its forms: cafe and cafes, party and parties, moved and moving."""
    for _ in range(2):
        for end, new in (("ies", "y"), ("ied", "y"), ("ing", ""), ("ed", ""), ("es", ""), ("s", ""), ("e", "")):
            if word.endswith(end) and len(word) - len(end) >= 3 and not word.endswith("ss"):
                word = word[:len(word) - len(end)] + new
                break
        else:
            break
    return word


def _roots(text):
    return {_root(w) for w in _plain_words(text)}


def _naming(text):
    """(roots that each name the thing, everyday roots that name it only together), from what he said about it."""
    words = _plain_words(text)
    long = [w for w in words if len(w) >= 4 and w not in _FILLER]
    names = [w for w in long if w not in _EVERYDAY] or [w for w in words if len(w) < 4 and w not in _TINY and not w.isdigit()]
    return {_root(w) for w in names}, set() if names else {_root(w) for w in long}


_EVERYDAY_ROOTS = {_root(w) for w in _EVERYDAY}
_FILLER_ROOTS = {_root(w) for w in _FILLER | _TINY}


def names_in(text):
    """The roots of the words in it that say what it's about, not "the" or "what"."""
    return _roots(text) - _FILLER_ROOTS


def memory_order(text):
    """("forget", the roots that name what to forget; empty for a bare "forget that"), ("remember", every root in it), or
    (None, set()). Only a request counts: "I forgot", "did you forget" and "don't forget" don't ask her to forget."""
    return _order(text)[:2]


def _order(text):
    """memory_order, and for a "forget" also every root he named the thing by, the everyday and short ones too."""
    t = re.sub(r"\b(st|dr|mr|mrs|ms|jr|sr)\.\s", r"\1 ", (text or "").replace("\u2019", "'"), flags=re.I)
    kept = set()
    for sentence in re.split(r"(?<=[.!?;])\s+|\n+", t):
        m = _FORGET_SAID.match(sentence)
        if m:
            thing = _NEW_THOUGHT.split(m.group(1).lstrip(" ,"), maxsplit=1)[0]
            names, together = _naming(thing)
            return "forget", names or together, names_in(thing)
        m = _REMEMBER_SAID.match(sentence)
        if m and not (sentence.rstrip().endswith("?") and re.match(r"\W*remember\b", sentence, re.I)):
            kept |= _roots(m.group(1))
    return ("remember" if kept else None), kept, set()


class Forgotten:
    """What her context leaves out right now. False when he has asked her to forget nothing."""

    def __init__(self):
        self.requests, self.rows, self.kept, self.away = [], set(), {}, {}

    def __bool__(self):
        return bool(self.requests or self.rows or self.away)

    def hides(self, text, row=None, at=None):
        """True when this line, memory or name carries something he asked her to forget. row: its id in the day log. at:
        when he said it, for something he asked her to keep: what he said after the request isn't covered by it."""
        if row is not None and (row in self.rows or row in self.away or any(row in r["rows"] for r in self.requests)):
            return True
        at = self.kept.get(row, at)
        asked = [r for r in self.requests if at is None or at < r["at"]]
        if not asked:
            return False
        roots = _roots(text)
        return any(r["any"] & roots or (r["all"] and r["all"] <= roots) for r in asked)

    def refuses(self, text, sources):
        """For the nightly run, which keeps things for good: only what is surely the thing he asked her to forget. sources:
        the day-log rows {id: at} a new memory was made from. Refused when he said none of them after asking, and the
        memory has every word he named the thing by, or comes only from the message a bare "forget that" meant. The same
        for a memory that says again what he took off the Memory page (put_away), when nothing new was said about it."""
        roots, newest = _roots(text), max((at for i, at in sources.items() if i not in self.rows), default=0)
        if sources and set(sources) <= set(self.away) and any(
                2 * len(roots & set(words)) > len(words) for i in sources for words in self.away[i]):
            return True
        return any(newest <= r["at"] and (r["said"] <= roots if r["said"] else bool(sources) and set(sources) <= r["rows"])
                   for r in self.requests)


PUT_AWAY = "put_away"      # in a day-log row's meta: the words of each memory he took off the Memory page that it says


def put_away(text, new=None):
    """He forgot or deleted a memory on the Memory page, or changed it (new: what it says now). The lines of today that say
    the same are marked: she doesn't quote them any more, and the nightly run doesn't learn it from them again. The mark is
    cleared with the day log, and when no line says it nothing is written. Never raises; returns how many were marked."""
    words = names_in(text)
    changed = words - _roots(new) if new is not None else words
    n = 0
    try:
        con = today_open()
        try:
            con.execute("begin immediate")
            for row, line, meta in con.execute("select id, text, meta from events where kind in ('message','reply','tool')"
                                               ).fetchall():
                roots = _roots(line)
                if roots & changed and 2 * len(roots & words) >= len(words):
                    meta = json.loads(meta or "{}")
                    meta[PUT_AWAY] = meta.get(PUT_AWAY, []) + [sorted(words)]
                    con.execute("update events set meta = ? where id = ?", (json.dumps(meta, sort_keys=True), row))
                    n += 1
            con.execute("commit")
        finally:
            con.close()
    except Exception as e:  # noqa: BLE001
        _log("today's lines not marked (%s)" % type(e).__name__)
        return 0
    return n


def forgotten(con):
    """What he asked her to forget, from the day log, minus what he asked her to remember after it."""
    out = Forgotten()
    for row, meta in con.execute("select id, meta from events where instr(meta, ?) > 0", ('"%s"' % PUT_AWAY,)):
        out.away[row] = json.loads(meta)[PUT_AWAY]
    his = con.execute("select id, at, chat_id, text from events where kind = 'message' order by at, id").fetchall()
    for i, (row, at, chat, text) in enumerate(his):
        order, words, said = _order(text)
        if order == "remember":
            out.kept[row] = at
            out.requests = [r for r in out.requests if not (r["needed"] and r["needed"] <= words)]
        elif order == "forget":
            after = next((e[1] for e in his[i + 1:] if e[2] is None or chat is None or e[2] == chat), None)
            # The request itself and what she answered to it are never quoted, also after he brings the thing back.
            out.rows |= {row} | _answer(con, at, after, chat)
            weak = words <= _EVERYDAY_ROOTS
            r = {"at": at, "any": set() if weak else words, "all": words if weak else set(), "needed": words, "rows": set(),
                 "said": said}
            for e in _just_before(his[:i], chat) if not words else ():
                r["rows"] |= {e[0]} | _answer(con, e[1], at, chat)
                r["needed"] = _naming(e[3])[0]
            out.requests.append(r)
    return out


def _just_before(earlier, chat):
    """His message just before a bare "forget that": the last one of this chat, and a later one whose chat isn't known,
    since it may be the one he means."""
    unsure = None
    for e in reversed(earlier):
        if chat is None or e[2] == chat:
            return [e] if unsure is None else [unsure, e]
        if e[2] is None and unsure is None:
            unsure = e
    return [] if unsure is None else [unsure]


def _answer(con, start, end, chat):
    """Her answer to the message he sent at start, before his next one at end: the replies known to be of that chat, else
    the first one, and the tools she used for it (tool rows don't say which chat they were for)."""
    out, tools, answered = set(), set(), False
    for i, kind, c in con.execute("select id, kind, chat_id from events where kind in ('reply', 'tool') and at >= ? and "
                                  "at < ? order by at, id", (start, float("inf") if end is None else end)):
        if kind == "tool":
            if not answered:
                tools.add(i)
        elif (c is not None and c == chat) or (not answered and (c is None or chat is None)):
            out.add(i)
            answered = True
    return out | tools if answered else out


# ---------- history: what Jordan may delete for good (wave 3, T162) ----------
# Only core/rivia_history.py calls these, only for Jordan, only from the app, after a preview and a confirm token. They
# work on a connection to an EXISTING day log (today.db) or one sealed copy of it (dream_archive/<night>.db), never
# create a file, never copy one, and leave the delete's transaction to the caller. Rivia has no tool for any of it.

def history_select(con, *, before=None, day=None, chat_id=None):
    """The day-log rows one history selection covers, as [(id, day, kind, photo file or None)], newest last.
    before: rows said before this time. day: rows of that New York day. chat_id: every row of that chat, with the
    mood/style 'line' rows made for its messages. Exactly one of the three. Never returns text."""
    if (before is not None) + (day is not None) + (chat_id is not None) != 1:
        raise ValueError("pick one of before, day or chat_id")
    if before is not None:
        rows = con.execute("select id, day, kind, meta from events where at < ? order by id", (float(before),))
    elif day is not None:
        rows = con.execute("select id, day, kind, meta from events where day = ? order by id", (day,))
    else:
        rows = con.execute("select id, day, kind, meta from events where chat_id = ? order by id", (chat_id,)).fetchall()
        lines = {"line:" + m[:70] for (m,) in con.execute(
            "select message_id from events where chat_id = ? and message_id is not null and kind != 'line'", (chat_id,))}
        extra = [r for r in con.execute("select id, day, kind, meta, message_id from events where kind = 'line'")
                 if r[4] in lines]
        rows = list(rows) + [r[:4] for r in extra]
    out = []
    for rid, d, kind, meta in rows:
        file = None
        if kind == "image":
            try:
                f = json.loads(meta or "{}").get("file")
                file = f if isinstance(f, str) else None
            except ValueError:
                file = None
        out.append((rid, d, kind, file))
    return sorted(out)


def history_message_ids(con, chat_id):
    """The message ids of one chat's day-log rows (his message ids, her reply ids, the ids a photo was sent for), so
    other stores that key their rows by message id can be found. Ids only, never text."""
    out = set()
    for mid, kind, meta in con.execute("select message_id, kind, meta from events where chat_id = ?", (chat_id,)):
        if isinstance(mid, str) and mid:
            out.add(mid[7:] if mid.startswith("before:") else mid)
        if kind == "image":
            try:
                f = json.loads(meta or "{}").get("for")
            except ValueError:
                f = None
            if isinstance(f, str) and f:
                out.add(f)
    return out


def history_delete(con, ids):
    """Delete exactly these day-log rows (their search-index entries go with them) inside the caller's open
    transaction. Returns how many rows went."""
    ids = [int(i) for i in ids]
    n = 0
    for i in range(0, len(ids), 500):
        part = ids[i:i + 500]
        n += con.execute("delete from events where id in (%s)" % ",".join("?" * len(part)), part).rowcount
    return n


def _history_open():
    path = store.db_path(TODAY)
    if not os.path.exists(path):
        return None
    return sqlite3.connect(path, timeout=10, isolation_level=None)


def _history_run(**sel):
    con = _history_open()
    if con is None:
        return 0
    try:
        con.execute("begin immediate")
        try:
            n = history_delete(con, [r[0] for r in history_select(con, **sel)])
            con.execute("commit")
            return n
        except Exception:
            con.execute("rollback")
            raise
    finally:
        con.close()


def prune_history(before):
    """Delete day-log rows said before `before` (a time). One transaction; a missing day log is a no-op."""
    return _history_run(before=before)


def delete_history(day=None, chat_id=None):
    """Delete one New York day's day-log rows, or one chat's. One transaction; a missing day log is a no-op."""
    return _history_run(day=day) if day is not None else _history_run(chat_id=chat_id)


def counts():
    """Numbers only, for status pages and logs: never any text."""
    out = {"today_events": 0, "today_days": 0, "memories": 0, "open_questions": 0, "archives": 0}
    con = today_open()
    try:
        out["today_events"] = con.execute("select count(*) from events").fetchone()[0]
        out["today_days"] = con.execute("select count(distinct day) from events").fetchone()[0]
    finally:
        con.close()
    con = memory_open()
    try:
        out["memories"] = con.execute("select count(*) from memories where status = 'active'").fetchone()[0]
        out["open_questions"] = con.execute("select count(*) from questions where status = 'open'").fetchone()[0]
    finally:
        con.close()
    d = archive_dir()
    out["archives"] = len([f for f in os.listdir(d) if f.endswith(".db")]) if os.path.isdir(d) else 0
    return out
