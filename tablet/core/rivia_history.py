# rivia_history.py: history auto-delete, and deleting a day or a chat (wishlist wave 3, T162).
#
# This deletes Jordan's data for good, so it is small and strict:
#   - OFF by default. The length is off, 3, 18 or 36 months, set only from the app.
#   - Only Jordan, only from the app door (app_button). Rivia has no tool for any of it (delete_data stays a hard limit),
#     and nothing here is reachable from a model, a routine, a goal or an agent.
#   - Deleting a day or a chat is two steps: preview() shows counts per store (numbers only, never text) and a token
#     good for 5 minutes and for exactly that preview; delete() recomputes the counts and refuses, with a fresh preview,
#     if anything changed. A token works once.
#   - Each store is one transaction (all or nothing); a store that fails is reported and left whole, and the nightly run
#     retries it. Files (photos, sealed day-log copies) can only go one by one: a failure there is reported the same way.
#   - Only what is listed in STORES is ever touched. Long-term memories, questions, mood and baseline, rules, settings,
#     triggers, places, sign-in, trust evidence, notebooks, projects, health, notification lines and the backup state
#     are not history and are never opened for writing here. Nothing here changes Rivia's mood or her baseline.
#   - today.db (the day log) is only deleted from, through rivia_memory (the module that owns it). Never copied.
#   - Drive backups made earlier may still hold older copies; every preview and the screen say so.
#
# History = records of past chats and activity (what each store is, and what in it counts, is listed in STORES and in
# the PR for this wave). When it was unclear whether something is history, it is NOT history (see the PR's questions).
#
# Standard library plus rivia_memory (day log) and rivia_store (paths).
import asyncio
import hashlib
import json
import os
import re
import secrets
import sqlite3
import sys
import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import rivia_memory as memory
import rivia_store as store

TZ = ZoneInfo("America/New_York")      # Jordan's day
ALLOWED_MONTHS = (0, 3, 18, 36)        # 0 = off
TOKEN_TTL_S = 300
BATCH = 500                            # rows per delete statement inside a store's transaction
NIGHTLY_AFTER = (5, 0)                 # New York time: after the dream's last start (rivia_dream.LAST_START)
RETRY_S = 3600                         # a failed night is tried again at most this often
RUNS_KEEP_S = 8 * 86400                # scheduler run marks newer than this stop a routine running twice
DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
PHOTO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}/[A-Za-z0-9_-]{1,100}\.jpg$")
CHAT_MAX = memory.ID_MAX
SETTINGS_DB = "history"
GOAL_DONE = "('done','stopped','declined')"
RESEARCH_DONE = "('done','failed','cancelled','timed_out')"      # never unknown_charge: that one is a money record
AGENT_OPEN = "('proposed','queued','waiting_jordan','approved','running')"
ITEM_DONE = "('accepted','rejected','undone')"

BACKUP_NOTE = ("Backups made earlier on Drive may still hold older copies of what you delete here. "
               "Deleting here never removes anything from Drive.")

_TOKENS = {}                           # token -> {digest, expires, sel, also_forget}; in memory only, gone on restart
_TEST_HOOK = None                      # tests: called inside each store's transaction before it commits


class HistoryError(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code = code


def _log(msg):
    print("rivia history: %s" % msg, file=sys.stderr)


# ---------------------------------------------------------------- time

def local(now):
    return datetime.fromtimestamp(now, TZ)


def midnight(d):
    """Epoch of 00:00 New York on date d (23-, 24- and 25-hour days all handled by the zone)."""
    return datetime.combine(d, datetime.min.time(), tzinfo=TZ).timestamp()


def cutoff_for(months, now):
    """The start (00:00 New York) of the day `months` calendar months before today, day clamped to the month's end."""
    t = local(now).date()
    y, m = divmod(t.year * 12 + (t.month - 1) - months, 12)
    m += 1
    last = (date(y + (m == 12), m % 12 + 1, 1) - timedelta(days=1)).day
    return midnight(date(y, m, min(t.day, last)))


class Window:
    """What one selection covers, in every unit the stores use."""

    def __init__(self, mode, now, *, cutoff=None, day=None, chat_id=None):
        self.mode, self.now, self.day, self.chat_id = mode, now, day, chat_id
        today = local(now).date()
        self.today = today.isoformat()
        self.today_lo = midnight(today)
        if mode == "age":
            self.lo, self.hi = 0.0, float(cutoff)
            self.dlo, self.dhi = "0000-00-00", local(cutoff).date().isoformat()
            self.nlo, self.nhi = self.dlo, self.dhi
        elif mode == "day":
            d = date.fromisoformat(day)
            self.lo, self.hi = midnight(d), midnight(d + timedelta(days=1))
            self.dlo, self.dhi = day, (d + timedelta(days=1)).isoformat()
            # the dream that summed up a day runs after midnight, so its report carries the next day's date
            self.nlo, self.nhi = self.dhi, (d + timedelta(days=2)).isoformat()
        else:
            self.lo = self.hi = 0.0
            self.dlo = self.dhi = self.nlo = self.nhi = ""
        # what the daily caps and the scheduler count on is never deleted
        self.hi_runs = min(self.hi, now - RUNS_KEEP_S)

    def params(self):
        return {"lo": self.lo, "hi": self.hi, "dlo": self.dlo, "dhi": self.dhi, "nlo": self.nlo, "nhi": self.nhi,
                "today": self.today, "today_lo": self.today_lo, "hi_runs": self.hi_runs}


# ---------------------------------------------------------------- opening what exists (never creating anything)

def _ro(name):
    p = store.db_path(name)
    if not os.path.exists(p):
        return None
    return sqlite3.connect("file:%s?mode=ro" % p, uri=True, timeout=5)


def _rw(name):
    p = store.db_path(name)
    if not os.path.exists(p):
        return None
    return sqlite3.connect(p, timeout=10, isolation_level=None)


def _tables(con):
    return {r[0] for r in con.execute("select name from sqlite_master where type = 'table'")}


def _fp(parts):
    h = hashlib.sha256()
    for p in parts:
        h.update(repr(p).encode())
    return h.hexdigest()[:32]


# ---------------------------------------------------------------- the SQL stores (routines, memory, research)
# One target = (table, the rows of it that are history, the other tables the where-clause reads). Targets run children
# first. rowid is used for every table, so the same code handles keys of any shape.

def T(table, where, needs=()):
    return {"table": table, "where": where, "needs": (table,) + tuple(needs)}


_RESEARCH_SUB = ("research_id in (select id from research where state in %s and coalesce(finished, created) >= :lo "
                 "and coalesce(finished, created) < :hi)" % RESEARCH_DONE)
_GOAL_SUB = ("job_id in (select id from jobs where kind = 'goal' and status in %s and created >= :lo and created < :hi)"
             % GOAL_DONE)
_ITEM_WHERE = "state in %s and coalesce(decided_at, created_at) >= :lo and coalesce(decided_at, created_at) < :hi" % ITEM_DONE

SQL_STORES = {
    "dream_reports": ("memory", [T("dream_reports", "night >= :nlo and night < :nhi")]),
    "memory_changes": ("memory", [T("changes", "at >= :lo and at < :hi")]),
    "talk_items": ("routines", [T("talk_queue", "status in ('told','dropped') and created >= :lo and created < :hi")]),
    "notes": ("routines", [T("notes", "status = 'seen' and at >= :lo and at < :hi")]),
    "routine_runs": ("routines", [T("runs", "finished is not null and status != 'running' and finished >= :lo "
                                            "and finished < :hi_runs")]),
    "goals": ("routines", [
        T("handoffs", _GOAL_SUB, ("jobs",)),
        T("job_runs", _GOAL_SUB + " and at < :today_lo", ("jobs",)),    # today's rows count toward today's budget
        T("jobs", "kind = 'goal' and status in %s and created >= :lo and created < :hi" % GOAL_DONE)]),
    "followups": ("routines", [
        T("followups", "kind in ('topic','promise') and status in ('done','dropped') and "
                       "coalesce(done_at, created_at) >= :lo and coalesce(done_at, created_at) < :hi"),
        # per-day counters and marks: never today's (they hold today's caps and stop a second morning check-in)
        T("followup_firings", "day >= :dlo and day < :dhi and day < :today"),
        T("followup_daily_counts", "day >= :dlo and day < :dhi and day < :today"),
        T("followup_checkins", "day >= :dlo and day < :dhi and day < :today")]),
    "agent_jobs": ("routines", [T("agent_jobs", "finished_at is not null and status not in %s and finished_at >= :lo "
                                                "and finished_at < :hi" % AGENT_OPEN)]),
    "research": ("research", [T("events", _RESEARCH_SUB, ("research",)), T("taps", _RESEARCH_SUB, ("research",)),
                              T("research", "state in %s and coalesce(finished, created) >= :lo and "
                                            "coalesce(finished, created) < :hi" % RESEARCH_DONE)]),
    "import_items": ("memory", [
        T("import_items", _ITEM_WHERE),
        # an import left with no items at all goes too; one that still has an item does not
        T("imports", "status in ('done','undone') and updated_at >= :lo and updated_at < :hi and id not in "
                     "(select import_id from import_items where not (%s))" % _ITEM_WHERE, ("import_items",))]),
}


def _rowids(con, tbls, target, params):
    if not set(target["needs"]) <= tbls:
        return []
    return [r[0] for r in con.execute("select rowid from %s where %s order by rowid" % (target["table"], target["where"]),
                                      params)]


def _sql_plan(db, targets, w, **_):
    con = _ro(db)
    if con is None:
        return {"count": 0, "fp": _fp([])}
    try:
        tbls = _tables(con)
        found = [(t["table"], _rowids(con, tbls, t, w.params())) for t in targets]
    finally:
        con.close()
    return {"count": sum(len(r) for _, r in found), "fp": _fp(found), "found": found}


def _sql_apply(db, targets, w, sid, **_):
    con = _rw(db)
    if con is None:
        return 0
    n = 0
    try:
        tbls = _tables(con)
        con.execute("begin immediate")
        try:
            found = [(t["table"], _rowids(con, tbls, t, w.params())) for t in targets]
            for table, rows in found:
                for i in range(0, len(rows), max(1, BATCH)):
                    part = rows[i:i + max(1, BATCH)]
                    n += con.execute("delete from %s where rowid in (%s)" % (table, ",".join("?" * len(part))),
                                     part).rowcount
            if _TEST_HOOK:
                _TEST_HOOK(sid)
            con.execute("commit")
        except Exception:
            con.execute("rollback")
            raise
    finally:
        con.close()
    return n


# ---------------------------------------------------------------- the day log, its sealed copies, the photos

def _event_files():
    """[(label, path)] of the day log and each sealed copy that exists."""
    out = []
    p = store.db_path(memory.TODAY)
    if os.path.exists(p):
        out.append(("today", p))
    d = memory.archive_dir()
    if os.path.isdir(d):
        out.extend((f, os.path.join(d, f)) for f in sorted(os.listdir(d)) if re.fullmatch(r"\d{4}-\d{2}-\d{2}\.db", f))
    return out


def _select_args(w):
    if w.mode == "age":
        return {"before": w.hi}
    return {"day": w.day} if w.mode == "day" else {"chat_id": w.chat_id}


def _events(w, which):
    """{label: [(id, day, kind, photo file)]} for the day log (which='today') or the sealed copies ('copies')."""
    out = {}
    for label, p in _event_files():
        if (label == "today") != (which == "today"):
            continue
        con = sqlite3.connect("file:%s?mode=ro" % p, uri=True, timeout=5)
        try:
            if "events" in _tables(con):
                out[label] = memory.history_select(con, **_select_args(w))
        finally:
            con.close()
    return out


def _events_plan(w, which, **_):
    found = _events(w, which)
    rows = [(k, [r[0] for r in v]) for k, v in sorted(found.items())]
    pairs = {(r[1], r[0]) for v in found.values() for r in v}
    return {"count": sum(len(v) for v in found.values()), "fp": _fp(rows), "pairs": pairs}


def _events_apply(w, which, sid, **_):
    n = 0
    for label, p in _event_files():
        if (label == "today") != (which == "today"):
            continue
        con = sqlite3.connect(p, timeout=10, isolation_level=None)
        try:
            if "events" not in _tables(con):
                continue
            con.execute("begin immediate")
            try:
                ids = [r[0] for r in memory.history_select(con, **_select_args(w))]
                for i in range(0, len(ids), max(1, BATCH)):
                    n += memory.history_delete(con, ids[i:i + max(1, BATCH)])
                if _TEST_HOOK:
                    _TEST_HOOK(sid)
                emptied = which == "copies" and not con.execute("select 1 from events limit 1").fetchone()
                con.execute("commit")
            except Exception:
                con.execute("rollback")
                raise
        finally:
            con.close()
        if emptied:
            os.remove(p)        # a sealed copy with nothing left in it
    return n


def _photo_files(w):
    """Relative paths (day/name.jpg) of the photos this selection covers that exist on disk."""
    base = memory.images_dir()
    found = set()
    if w.mode == "chat":
        for v in list(_events(w, "today").values()) + list(_events(w, "copies").values()):
            found.update(r[3] for r in v if r[2] == "image" and r[3] and PHOTO_RE.match(r[3]))
        return sorted(f for f in found if os.path.isfile(os.path.join(base, f)))
    if not os.path.isdir(base):
        return []
    for d in sorted(os.listdir(base)):
        if not DAY_RE.match(d) or not os.path.isdir(os.path.join(base, d)):
            continue
        if (w.mode == "day" and d == w.day) or (w.mode == "age" and d < w.dhi):
            found.update("%s/%s" % (d, f) for f in os.listdir(os.path.join(base, d)) if PHOTO_RE.match("%s/%s" % (d, f)))
    return sorted(found)


def _photos_plan(w, **_):
    files = _photo_files(w)
    return {"count": len(files), "fp": _fp(files)}


def _photos_apply(w, sid, **_):
    n = 0
    base = memory.images_dir()
    files = _photo_files(w)
    for rel in files:
        os.remove(os.path.join(base, rel))
        n += 1
        folder = os.path.dirname(os.path.join(base, rel))
        try:
            os.rmdir(folder)     # only when it is empty
        except OSError:
            pass
    if _TEST_HOOK:
        _TEST_HOOK(sid)
    return n


# ---------------------------------------------------------------- saved wording (body.db: the mood tables)
# Rows of the mood tables that were made for his messages hold words he or she wrote. The WORDS go; every number stays,
# so her mood and skills do not change. Rows newer than a day are left (the reading, style and trust code still
# works from them) and are cleaned by the next delete of that day or the nightly run once they are a day old.
#   expression_replies  rows deleted (not 'waiting' ones); a row still waiting for its verdict keeps its numbers and loses
#                       its wording (plain, reworded, changed, why)
#   reading_messages    said -> null        reading_log  topic -> null, and 'question'/'phrase' removed from its row
#   trust_feedback      text, note -> null
RECENT_S = 86400
WORDS_BODY = "body"
PROOF_DB = "checkin_proof"
WORD_JSON_KEYS = ("question", "phrase")


def _chat_mids(w):
    if w.mode != "chat":
        return None
    mids = set()
    for _, path in _event_files():
        c = sqlite3.connect("file:%s?mode=ro" % path, uri=True, timeout=5)
        try:
            if "events" in _tables(c):
                mids |= memory.history_message_ids(c, w.chat_id)
        finally:
            c.close()
    return mids


def _proof_rows(con, w, mids, schema="main"):
    """Select proof messages and any frozen check-in that used them."""
    if mids is None:
        messages = con.execute(f"select message_id, text_hash from {schema}.messages where at >= ? and at < ?",
                               (w.lo, w.hi)).fetchall()
    else:
        messages = [(mid, digest) for mid, digest in con.execute(f"select message_id, text_hash from {schema}.messages")
                    if mid in mids]
    checkins = []
    for sid, refs in con.execute(f"select source_id, contributors from {schema}.checkins"):
        if any((mid in mids if mids is not None else w.lo <= at < w.hi)
               for mid, at, _, _ in json.loads(refs)):
            checkins.append(sid)
    return sorted(messages), sorted(checkins)


def _body_rows(con, w, mids, recent=False):
    """{'expr_delete': [rowid], 'expr_blank': [rowid], 'reading': [rowid], 'readlog': [(rowid, new_row, )], 'trust': [rowid]}"""
    tbls = _tables(con)
    p = {"lo": w.lo, "hi": min(w.hi, w.now - RECENT_S)}
    if recent:      # the rows this selection covers that are too young to clear now
        p = {"lo": max(w.lo, w.now - RECENT_S), "hi": w.hi if w.mode != "chat" else w.now + 1.0}
    if mids is not None and not recent:
        p["lo"], p["hi"] = 0.0, w.now - RECENT_S

    def pick(table, cols, extra=""):
        if table not in tbls:
            return []
        rows = con.execute("select rowid, %s, at from %s where at >= :lo and at < :hi %s order by rowid" % (cols, table, extra), p)
        out = []
        for r in rows.fetchall():
            if mids is not None and r[1] not in mids:
                continue
            out.append(r)
        return out

    out = {"expr_delete": [], "expr_blank": [], "reading": [], "readlog": [], "trust": []}
    ats = {}                                   # (kind, rowid) -> when the row was made (to know when it is a day old)
    for r in pick("expression_replies", "message_id, judged, asks, plain, reworded, changed, why",
                  "and outcome != 'waiting'"):
        if r[2] or not r[3]:
            out["expr_delete"].append(r[0])
            ats[("expr", r[0])] = r[-1]
        elif r[4] != "" or r[5] is not None or r[6] is not None or r[7] is not None:    # not already blanked
            out["expr_blank"].append(r[0])
            ats[("expr", r[0])] = r[-1]
    for key, table, kind, cond in (("reading", "reading_messages", "reading", "and said is not null"),
                                   ("trust", "trust_feedback", "trust", "and (text is not null or note is not null)")):
        for r in pick(table, "message_id", cond):
            out[key].append(r[0])
            ats[(kind, r[0])] = r[-1]
    if w.mode != "chat" and "reading_log" in tbls:       # no message link: day and age only
        for rid, topic, row, when in con.execute("select rowid, topic, row, at from reading_log where at >= :lo and "
                                                 "at < :hi order by rowid", p).fetchall():
            try:
                d = json.loads(row)
            except ValueError:
                d = {}
            if topic is not None or (isinstance(d, dict) and any(k in d for k in WORD_JSON_KEYS)):
                out["readlog"].append((rid, json.dumps({k: v for k, v in d.items() if k not in WORD_JSON_KEYS},
                                                       sort_keys=True)))
                ats[("readlog", rid)] = when
    out["ats"] = sorted([k[0], k[1], v] for k, v in ats.items())
    return out


def _pending():
    try:
        v = json.loads(_meta("pending_wording", "[]") or "[]")
    except ValueError:
        return []
    return [x for x in v if isinstance(x, list) and len(x) == 3 and isinstance(x[0], str)] if isinstance(v, list) else []


def _remember_pending(later):
    """Ids only (kind, rowid, when it was made): rows too young to clear when he deleted, cleared once a day old."""
    if later:
        merged = {(k, i): a for k, i, a in _pending()}
        merged.update({(k, i): a for k, i, a in later})
        _set_meta(pending_wording=json.dumps(sorted([k, i, a] for (k, i), a in merged.items())))


def clear_pending(now=None):
    """Clear the wording of remembered rows that are now a day old, even when auto-delete is off. Numbers stay.
    Returns how many rows were cleared. One transaction; rows that vanished or are still too young are kept or dropped."""
    now = time.time() if now is None else now
    todo = _pending()
    ready = [x for x in todo if x[2] < now - RECENT_S]
    if not ready:
        return 0
    n = 0
    con = _rw(WORDS_BODY)
    if con is not None:
        try:
            tbls = _tables(con)
            con.execute("begin immediate")
            try:
                for kind, rid, _when in ready:
                    if kind == "expr" and "expression_replies" in tbls:
                        r = con.execute("select outcome, judged, asks from expression_replies where rowid = ?", (rid,)).fetchone()
                        if r is None or r[0] == "waiting":
                            continue
                        if r[1] or not r[2]:
                            n += con.execute("delete from expression_replies where rowid = ?", (rid,)).rowcount
                        else:
                            n += con.execute("update expression_replies set plain = '', reworded = null, changed = null, "
                                             "why = null where rowid = ?", (rid,)).rowcount
                    elif kind == "reading" and "reading_messages" in tbls:
                        n += con.execute("update reading_messages set said = null where rowid = ?", (rid,)).rowcount
                    elif kind == "trust" and "trust_feedback" in tbls:
                        n += con.execute("update trust_feedback set text = null, note = null where rowid = ?", (rid,)).rowcount
                    elif kind == "readlog" and "reading_log" in tbls:
                        r = con.execute("select row from reading_log where rowid = ?", (rid,)).fetchone()
                        if r:
                            try:
                                d = json.loads(r[0])
                            except ValueError:
                                d = {}
                            d = {k: v for k, v in d.items() if k not in WORD_JSON_KEYS} if isinstance(d, dict) else {}
                            n += con.execute("update reading_log set topic = null, row = ? where rowid = ?",
                                             (json.dumps(d, sort_keys=True), rid)).rowcount
                if _TEST_HOOK:
                    _TEST_HOOK("pending_wording")
                con.execute("commit")
            except Exception:
                con.execute("rollback")
                raise
        finally:
            con.close()
    left = [x for x in todo if x not in ready]
    _set_meta(pending_wording=json.dumps(sorted(left)))
    return n


def later_line(n):
    return "%d recent mood note%s will be cleared within two days" % (n, "" if n == 1 else "s") if n else None


def _wording_plan(w, **_):
    mids = _chat_mids(w)
    rows, later = {}, []
    con = _ro(WORDS_BODY)
    if con is not None:
        try:
            rows = _body_rows(con, w, mids)
            later = _body_rows(con, w, mids, recent=True)["ats"]
        finally:
            con.close()
        rows.pop("ats")
    con = _ro(PROOF_DB)
    if con is not None:
        try:
            rows["proof_messages"], rows["proof_checkins"] = _proof_rows(con, w, mids)
        finally:
            con.close()
    return {"count": sum(len(v) for v in rows.values()), "fp": _fp(sorted(rows.items())), "later": later}


def _wording_apply(w, sid, **_):
    mids = _chat_mids(w)
    con = _rw(WORDS_BODY)
    has_body = con is not None
    if con is None:
        con = _rw(PROOF_DB)
        if con is None:
            return 0
    try:
        proof_schema = None
        if not has_body:
            proof_schema = "main"
        elif os.path.isfile(store.db_path(PROOF_DB)):
            con.execute("attach database ? as proof", (store.db_path(PROOF_DB),))
            proof_schema = "proof"
        if proof_schema:
            con.execute(f"pragma {proof_schema}.secure_delete = on")
        con.execute("begin immediate")
        try:
            n = 0
            if proof_schema:
                messages, checkins = _proof_rows(con, w, mids, proof_schema)
                n += con.executemany(f"delete from {proof_schema}.messages where message_id = ?",
                                     [(mid,) for mid, _ in messages]).rowcount
                n += con.executemany(f"delete from {proof_schema}.checkins where source_id = ?",
                                     [(source_id,) for source_id in checkins]).rowcount
            rows = _body_rows(con, w, mids) if has_body else {}
            for key, sql in (("expr_delete", "delete from expression_replies where rowid = ?"),
                             ("expr_blank", "update expression_replies set plain = '', reworded = null, changed = null, "
                                            "why = null where rowid = ?"),
                             ("reading", "update reading_messages set said = null where rowid = ?"),
                             ("trust", "update trust_feedback set text = null, note = null where rowid = ?")):
                ids = rows.get(key, ())
                for i in range(0, len(ids), max(1, BATCH)):
                    n += con.executemany(sql, [(x,) for x in ids[i:i + max(1, BATCH)]]).rowcount
            for rid, new in rows.get("readlog", ()):
                con.execute("update reading_log set topic = null, row = ? where rowid = ?", (new, rid))
                n += 1
            if _TEST_HOOK:
                _TEST_HOOK(sid)
            con.execute("commit")
        except Exception:
            con.execute("rollback")
            raise
    finally:
        con.close()
    return n


# ---------------------------------------------------------------- the stores (one table, in the order they run)
# Order matters: photos and saved wording are found through the day-log rows of a chat, so they run before it.
# "what" is the plain-English list of what counts as history in that store; the rest of each store is not touched.

STORES = [
    {"id": "photos", "label": "Photos you sent", "what": "the photo files in the images folder (by day, or the ones "
     "sent in the chat)", "plan": _photos_plan, "apply": _photos_apply, "chat": True},
    {"id": "saved_wording", "label": "Saved wording", "what": "the words kept in her mood tables for those messages "
     "(her reworded replies, what he said about how he is, his feedback notes) and saved check-in proof. "
     "Mood-table wording from the last day is cleaned once it is a day old. Check-in proof is removed immediately. "
     "The numbers used for mood and skills stay", "plan": _wording_plan,
     "apply": _wording_apply, "chat": True},
    {"id": "day_log", "label": "Today's unsorted messages", "what": "day-log rows (his messages, her replies, the mood "
     "and style lines made for them, photo rows, tool rows) not yet sorted by the dream",
     "plan": lambda w, **k: _events_plan(w, "today"), "apply": lambda w, sid, **k: _events_apply(w, "today", sid),
     "chat": True},
    {"id": "day_log_copies", "label": "Sealed copies of past day logs", "what": "rows of the 3-night sealed copies "
     "(dream_archive); a copy left empty is removed", "plan": lambda w, **k: _events_plan(w, "copies"),
     "apply": lambda w, sid, **k: _events_apply(w, "copies", sid), "chat": True},
    {"id": "dream_reports", "label": "Dream reports", "what": "the reports the nightly dream wrote (a day's report "
     "is the one written the night after it)", "sql": "dream_reports"},
    {"id": "memory_changes", "label": "Memory change log", "what": "the log of what changed in her memories (the "
     "memories themselves stay)", "sql": "memory_changes"},
    {"id": "talk_items", "label": "Things she wanted to bring up", "what": "talk items already told or dropped; "
     "ones still waiting stay", "sql": "talk_items"},
    {"id": "notes", "label": "Routine notes you have read", "what": "notes marked seen; waiting notes stay",
     "sql": "notes"},
    {"id": "routine_runs", "label": "Routine run history", "what": "finished run records older than 8 days (newer "
     "ones tell the scheduler what already ran)", "sql": "routine_runs"},
    {"id": "goals", "label": "Finished goals", "what": "goals that are done, stopped or declined, with their run "
     "rows (not today's) and hand-off; open goals and routines stay", "sql": "goals"},
    {"id": "followups", "label": "Finished follow-ups", "what": "topics and promises already done or dropped, and "
     "the daily firing and check-in marks of past days; active ones and today's marks stay", "sql": "followups"},
    {"id": "agent_jobs", "label": "Finished agent jobs", "what": "agent jobs that ended; open ones stay",
     "sql": "agent_jobs"},
    {"id": "research", "label": "Finished research", "what": "research that is done, failed, cancelled or timed "
     "out, with its events; running ones, charges of unknown outcome and the spend ledger stay", "sql": "research"},
    {"id": "import_items", "label": "Reviewed import items", "what": "import items you already accepted, rejected "
     "or undid (the memories they made stay), and imports left empty", "sql": "import_items"},
]
for _s in STORES:
    if "sql" in _s:
        _db, _targets = SQL_STORES[_s["sql"]]
        _s["plan"] = (lambda db, ts: lambda w, **k: _sql_plan(db, ts, w))(_db, _targets)
        _s["apply"] = (lambda db, ts: lambda w, sid, **k: _sql_apply(db, ts, w, sid))(_db, _targets)
STORE_IDS = [s["id"] for s in STORES]


def _plan_all(w):
    """{store id: plan or {'error': type}} for every store that applies to this selection (chats: only those with a link)."""
    out = {}
    for s in STORES:
        if w.mode == "chat" and not s.get("chat"):
            out[s["id"]] = {"count": 0, "fp": _fp([])}
            continue
        try:
            out[s["id"]] = s["plan"](w)
        except Exception as e:  # noqa: BLE001  (an unreadable store is shown, never hidden)
            _log("%s could not be read (%s)" % (s["id"], type(e).__name__))
            out[s["id"]] = {"count": 0, "fp": "error", "error": type(e).__name__}
    return out


def _apply_all(w, plans=None):
    report, failed = {}, []
    for s in STORES:
        if w.mode == "chat" and not s.get("chat"):
            continue
        # Keep the message IDs available for a retry if proof could not be removed.
        if (w.mode == "chat" and "saved_wording" in failed and s["id"] in ("day_log", "day_log_copies")
                and os.path.isfile(store.db_path(PROOF_DB))):
            report[s["id"]] = {"failed": "saved_wording"}
            failed.append(s["id"])
            continue
        if plans and plans.get(s["id"], {}).get("error"):
            report[s["id"]] = {"failed": plans[s["id"]]["error"]}
            failed.append(s["id"])
            continue
        try:
            report[s["id"]] = {"deleted": s["apply"](w, s["id"])}
        except Exception as e:  # noqa: BLE001  (only the error type is shown)
            _log("%s failed and was left whole (%s)" % (s["id"], type(e).__name__))
            report[s["id"]] = {"failed": type(e).__name__}
            failed.append(s["id"])
    return report, failed


# ---------------------------------------------------------------- memories made from what is deleted (kept; may be forgotten)

def _memories_from(w, plans):
    """Ids of ACTIVE long-term memories whose source is the deleted day, or an event of the deleted chat."""
    if w.mode == "age":
        return []
    pairs = set()
    for sid in ("day_log", "day_log_copies"):
        pairs |= plans.get(sid, {}).get("pairs", set())
    con = _ro("memory")
    if con is None:
        return []
    try:
        if "memories" not in _tables(con):
            return []
        out = []
        for mid, source in con.execute("select id, source from memories where status = 'active' order by id"):
            try:
                entries = json.loads(source or "[]")
            except ValueError:
                continue
            for e in entries if isinstance(entries, list) else []:
                if not isinstance(e, dict):
                    continue
                if w.mode == "day" and e.get("day") == w.day:
                    out.append(mid)
                    break
                if w.mode == "chat" and any((e.get("day"), i) in pairs for i in e.get("event_ids") or []
                                            if isinstance(i, int)):
                    out.append(mid)
                    break
        return out
    finally:
        con.close()


def _forget(ids, now):
    """Status 'forgotten' (never a hard delete) for these memories, one transaction, logged in the memory change log."""
    if not ids:
        return 0
    con = _rw("memory")
    if con is None:
        return 0
    try:
        con.execute("begin immediate")
        try:
            n = 0
            for i in range(0, len(ids), max(1, BATCH)):
                part = ids[i:i + max(1, BATCH)]
                n += con.execute("update memories set status = 'forgotten', updated_at = ? where status = 'active' and "
                                 "id in (%s)" % ",".join("?" * len(part)), [now] + part).rowcount
                for mid in part:
                    con.execute("insert into changes(at, door, memory_id, action, note) values (?, 'history', ?, "
                                "'forgotten', 'forgotten with a deleted day or chat')", (now, mid))
            if _TEST_HOOK:
                _TEST_HOOK("memories")
            con.execute("commit")
            return n
        except Exception:
            con.execute("rollback")
            raise
    finally:
        con.close()


# ---------------------------------------------------------------- settings (numbers only; ~/rivia/history.db)

def _settings_con(create=False):
    if create:
        return store.connect(SETTINGS_DB, "")
    return _ro(SETTINGS_DB)


def _meta(key, default=None):
    con = _settings_con()
    if con is None:
        return default
    try:
        if "meta" not in _tables(con):
            return default
        return store.get_meta(con, key, default)
    finally:
        con.close()


def _set_meta(**pairs):
    con = _settings_con(create=True)
    try:
        for k, v in pairs.items():
            store.set_meta(con, k, v)
    finally:
        con.close()
    try:
        os.chmod(store.db_path(SETTINGS_DB), 0o600)
    except OSError:
        pass


def get_settings(now=None):
    try:
        months = int(_meta("months", 0))
    except (TypeError, ValueError):
        months = 0
    if months not in ALLOWED_MONTHS:
        months = 0
    try:
        report = json.loads(_meta("last_report", "null") or "null")
    except ValueError:
        report = None
    return {"months": months, "options": list(ALLOWED_MONTHS), "last_run": _meta("last_run"), "last_report": report,
            "backup_note": BACKUP_NOTE}


def set_months(months):
    if type(months) is not int or months not in ALLOWED_MONTHS:
        raise HistoryError("bad_request", "send months as one of %s (0 is off)" % ", ".join(str(m) for m in ALLOWED_MONTHS))
    _set_meta(months=months)
    return get_settings()


# ---------------------------------------------------------------- preview and delete a day or a chat

def _window(now, day=None, chat_id=None):
    if (day is None) == (chat_id is None):
        raise HistoryError("bad_request", "send a day or a chat_id, not both and not neither")
    if day is not None:
        if not isinstance(day, str) or not DAY_RE.match(day):
            raise HistoryError("bad_request", "day must look like 2026-12-10")
        try:
            date.fromisoformat(day)
        except ValueError:
            raise HistoryError("bad_request", "that is not a real day") from None
        return Window("day", now, day=day)
    if not isinstance(chat_id, str) or not 0 < len(chat_id) <= CHAT_MAX:
        raise HistoryError("bad_request", "chat_id must be 1-%d characters" % CHAT_MAX)
    return Window("chat", now, chat_id=chat_id)


def _digest(sel, also_forget, plans, forget_ids):
    return _fp([sel, bool(also_forget), sorted((k, v["count"], v["fp"]) for k, v in plans.items()), sorted(forget_ids)])


def preview(*, day=None, chat_id=None, also_forget=False, now=None):
    """Counts per store for one day or one chat (numbers only) and a token for exactly this. Changes nothing."""
    now = time.time() if now is None else now
    if not isinstance(also_forget, bool):
        raise HistoryError("bad_request", "also_forget is true or false")
    w = _window(now, day, chat_id)
    plans = _plan_all(w)
    forget_ids = _memories_from(w, plans)
    sel = {"day": day} if day is not None else {"chat_id": chat_id}
    for t in [t for t, v in _TOKENS.items() if v["expires"] < now - 3600]:
        _TOKENS.pop(t, None)           # long-dead tokens only; a recent one still answers "expired"
    token = secrets.token_urlsafe(24)
    _TOKENS[token] = {"digest": _digest(sel, also_forget, plans, forget_ids), "expires": now + TOKEN_TTL_S, "sel": sel,
                      "also_forget": also_forget}
    stores = []
    for s in STORES:
        p = plans[s["id"]]
        row = {"id": s["id"], "label": s["label"], "what": s["what"], "count": p["count"]}
        if p.get("error"):
            row["error"] = p["error"]
        if w.mode == "chat" and not s.get("chat"):
            row["note"] = "not tied to a chat"
        stores.append(row)
    notes = ["Long-term memories are never deleted.",
             "Memories made from this %s stay%s." % (w.mode, " (you chose to also forget them)" if also_forget
                                                    else "; you can also forget them"),
             "Her mood, her settings, rules, places and sign-in are not touched."]
    if w.mode == "day" and day == w.today:
        notes.append("Today's counters and check-in marks stay, so her daily limits are not reset.")
    later = later_line(len(plans["saved_wording"].get("later", [])))
    if later:
        notes.append(later + " (their numbers stay).")
    return {"ok": True, "kind": w.mode, "day": day, "chat_id": chat_id, "token": token, "expires_at": now + TOKEN_TTL_S,
            "later": later, "stores": stores, "total": sum(s["count"] for s in stores),
            "memories": {"from_it": len(forget_ids), "forget": also_forget}, "notes": notes, "backup_note": BACKUP_NOTE}


def _err(code, msg, **extra):
    return {"ok": False, "code": code, "error": msg, **extra}


def delete(token, now=None):
    """Delete what the preview behind this token showed, if it is still exactly that. Returns (status, reply)."""
    now = time.time() if now is None else now
    if not isinstance(token, str) or not token or len(token) > 200:
        return 400, _err("bad_request", "send the token from the preview")
    entry = _TOKENS.pop(token, None)
    if entry is None:
        return 409, _err("unknown_token", "that token is unknown or already used; preview again")
    if now > entry["expires"]:
        return 409, _err("token_expired", "that token is older than 5 minutes; preview again")
    sel, also_forget = entry["sel"], entry["also_forget"]
    try:
        w = _window(now, **sel)
        plans = _plan_all(w)
        forget_ids = _memories_from(w, plans)
    except HistoryError as e:
        return 400, _err(e.code, str(e))
    if _digest(sel, also_forget, plans, forget_ids) != entry["digest"]:
        fresh = preview(also_forget=also_forget, now=now, **sel)
        return 409, _err("changed", "something changed since the preview; nothing was deleted. Check the new counts.",
                         preview=fresh)
    report, failed = _apply_all(w, plans)
    later = plans["saved_wording"].get("later", [])
    if "saved_wording" not in failed:
        try:
            _remember_pending(later)           # ids only; cleared by the first nightly pass after they are a day old
        except Exception as e:  # noqa: BLE001
            _log("could not remember recent rows (%s)" % type(e).__name__)
            later = []
    else:
        later = []
    forgotten = 0
    if also_forget and forget_ids:
        try:
            forgotten = _forget(forget_ids, now)
        except Exception as e:  # noqa: BLE001
            _log("forgetting memories failed (%s)" % type(e).__name__)
            report["memories"] = {"failed": type(e).__name__}
            failed.append("memories")
    return 200, {"ok": not failed, "failed": failed, "stores": report,
                 "total_deleted": sum(v.get("deleted", 0) for v in report.values()),
                 "memories": {"forgotten": forgotten}, "later": later_line(len(later)), "backup_note": BACKUP_NOTE}


# ---------------------------------------------------------------- the nightly run

def prune(now=None):
    """Delete everything older than the chosen length, in every store. A store that fails is left whole and reported."""
    now = time.time() if now is None else now
    months = get_settings()["months"]
    if not months:
        return {"ran": False, "failed": [], "stores": {}, "deleted": 0}
    cut = cutoff_for(months, now)
    w = Window("age", now, cutoff=cut)
    report, failed = _apply_all(w)
    out = {"ran": True, "months": months, "cutoff_day": w.dhi, "failed": failed, "stores": report,
           "deleted": sum(v.get("deleted", 0) for v in report.values())}
    return out


def tick(now=None):
    """Once a night after the dream (05:00 New York): prune (when a length is chosen), and clear the wording of rows
    that were too young when he deleted them (always, even with auto-delete off). A night with a failed store is tried
    again an hour later and is not marked done. Returns the report, or None when it did nothing."""
    now = time.time() if now is None else now
    try:
        months = get_settings()["months"]
        t = local(now)
        today = t.date().isoformat()
        if (t.hour, t.minute) < NIGHTLY_AFTER:
            return None
        out = None
        try:
            tried = float(_meta("last_try", 0))
        except (TypeError, ValueError):
            tried = 0.0
        if months and _meta("last_run") != today and now - tried >= RETRY_S:
            _set_meta(last_try=now)
            out = prune(now)
            _set_meta(last_report=json.dumps({"day": today, "failed": out["failed"], "deleted": out["deleted"],
                                              "stores": out["stores"]}),
                      **({} if out["failed"] else {"last_run": today}))
        if _pending() and _meta("last_pending") != today:
            try:
                cleared = clear_pending(now)
                _set_meta(last_pending=today)
                out = dict(out or {"ran": False, "failed": [], "stores": {}, "deleted": 0}, pending_cleared=cleared)
            except Exception as e:  # noqa: BLE001  (left in the list; tried again tomorrow)
                _log("clearing recent wording failed (%s)" % type(e).__name__)
                out = dict(out or {"ran": False, "stores": {}, "deleted": 0}, failed=["pending_wording"])
        return out
    except Exception as e:  # noqa: BLE001  (never raises into the timer)
        _log("the nightly run stopped (%s)" % type(e).__name__)
        return None


async def loop():
    """The timer: look once a minute. The server starts it (one line there); RIVIA_HISTORY=0 keeps it from starting."""
    while True:
        try:
            await asyncio.to_thread(tick)
        except Exception as e:  # noqa: BLE001
            _log("timer pass failed (%s)" % type(e).__name__)
        await asyncio.sleep(60)


def loop_enabled():
    return os.environ.get("RIVIA_HISTORY", "1").strip().lower() not in ("0", "false", "off", "no")
