# rivia_mail_watch.py (core): watching Gmail for new mail, every 5 minutes (T161). Spec: coord/specs/w2-email.md.
#
#   A. Email triggers: when a new email matches a trigger's from / subject_has / important, the trigger fires through
#      rivia_triggers.on_email (cooldown, caps, ladder, talk only). Only the sender, the subject and Gmail's Important
#      mark are looked at; no body is fetched, and the email's words never go into a topic, a reason or a prompt.
#   B. Writing to Rivia by email: Jordan's own Gmail label (setting mail_label, default "Rivia"; the feature is OFF
#      until he turns it on in the app). Mail he sends HIMSELF is meant for her if it has his label, or went to his
#      address with the tag +rivia. The proof it is his is Gmail's own SENT label plus From and To both his own
#      address (gmail_connector.verify_owner_mail); mail from outside never crosses that. The talk item is always
#      "You sent me an email" (no subject, no text); its reason names the message id and says to read it with gmail_read_email, which marks the text
#      as outside text. No email text is stored on the tablet. Anything it asks for that acts needs his tap.
#
# Safety rules (each has a test in tests/test_mail_watch.py):
#   M1  Only while the Gmail connector's switch is on; checked again before every fetch and every firing.
#   M2  The only Gmail permission used is gmail.readonly. No send, no label change, nothing is written to Gmail.
#   M3  The owner's address is asked of Google at run time. No address is stored here, in a test, in a log.
#   M4  Nothing about an email is logged except counts. State (ids, times, counts) lives in routines.db meta.
#   M5  Once only, by design (round 6): every message id, per purpose (trigger, to her), is a row in routines.db's
#       mail_seen table that goes found -> delivered. A row is inserted only if absent, so two processes can't both find
#       it; delivery is idempotent (the talk queue itself refuses a second item for the same source and id, and the
#       trigger side records the message's hash in the same transaction as its firing), so a crash between found and
#       delivered can neither lose nor repeat one: found rows are delivered again at the next tick, on start included.
#   M6  The first poll only seeds the list of ids and fires nothing; mail from before a trigger was armed or
#       writing to her was turned on is never acted on (checked again right before delivering), and nor is mail
#       older than a day. The look-back goes back to the last poll that found everything (a day at most) and moves
#       forward only when everything found has been fetched, so mail from an outage is handled once.
#   M7  At most 10 messages fetched a poll, 8 seconds in all, backing off (5 min -> 1 h) after errors; at most
#       10 mail-to-Rivia talk items a day.
#   M8  The label setting and the on/off are changed only from the app (door app_button); Rivia has no tool for it.
import hashlib
import json
import sqlite3
import sys
import threading
import time
from contextlib import closing

import rivia_routines as routines
import rivia_time as rtime

POLL_EVERY_S = 300
MAX_BACKOFF_S = 3600
RETRY_GIVE_UP_S = 24 * 3600
RETRY_MAX = 50
PERMISSION_LINE = "Rivia needs your permission to read Gmail: Connectors, then Gmail."
PROBLEMS = {
    "permission": PERMISSION_LINE,
    "list_failed": "Gmail didn't answer the last check. Rivia will try again later.",
    "profile_failed": "Rivia couldn't find out which Google account is signed in, so mail to her is paused.",
    "fetch_failed": "Rivia couldn't read your mail on the last check. She will try again later.",
}
FRESH_S = 2 * 3600            # the usual look-back
LOOKBACK_MAX_S = 24 * 3600    # after an outage or a retry: back to the last good poll, never more than a day
SEEN_KEEP = 300
B_PER_DAY = 10
MAIL_TOPIC = "You sent me an email"
DEFAULT_LABEL = "Rivia"
DOOR = "app_button"
CONNECTOR = "gmail"
SWITCH = "connector.gmail"

K_STATE = "mail_watch_state"
K_LABEL = "mail_label"
K_ON = "mail_label_on"          # part B: "write to her"
K_WATCH = "mail_watch_on"       # part A: watching for email triggers (default on)
K_ON_AT = "mail_label_on_at"

_LOCK = threading.Lock()


class MailWatchError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _log(msg):
    print("rivia mail watch: %s" % msg, file=sys.stderr)


# ---------- settings (routines.db meta) ----------

def _meta_get(key, default=None):
    try:
        db = routines._open_ro()
        if db is None:
            return default
        with closing(db):
            row = db.execute("select value from meta where key=?", (key,)).fetchone()
        return row[0] if row else default
    except sqlite3.Error:
        return default


def _meta_set(pairs):
    with closing(routines._open_rw()) as db:
        for key, value in pairs.items():
            db.execute("insert or replace into meta(key, value) values(?, ?)", (key, str(value)))


def _gmail_module():
    """The loaded Gmail connector module, or None."""
    try:
        import rivia_connectors as connectors
        if not connectors.is_loaded(CONNECTOR):
            return None
        return sys.modules.get("rivia_connector_%s" % CONNECTOR)
    except Exception:  # noqa: BLE001
        return None


def _valid_label(name):
    module = _gmail_module()
    check = getattr(module, "valid_mail_label", None) if module is not None else None
    if callable(check):
        return bool(check(name))
    return isinstance(name, str) and 0 < len(name) <= 60 and name == name.strip()


def get_settings():
    """{"watch": bool, "write_to_her": bool, "label": str, "default_label": "Rivia"}. Watching for email triggers
    is on by default (it does nothing without a trigger); writing to her is off until Jordan turns it on."""
    label = _meta_get(K_LABEL, DEFAULT_LABEL)
    return {"watch": _meta_get(K_WATCH, "1") == "1", "write_to_her": _meta_get(K_ON, "0") == "1",
            "label": label if _valid_label(label) else DEFAULT_LABEL, "default_label": DEFAULT_LABEL}


def set_settings(*, watch=None, write_to_her=None, label=None, door=None, now=None):
    """Jordan's choices, from the app only (M8). Turning writing on starts the clock: mail from before is ignored."""
    if door != DOOR:
        raise MailWatchError("not_allowed", "app only")
    for value in (watch, write_to_her):
        if value is not None and type(value) is not bool:
            raise MailWatchError("bad_request", "that must be true or false")
    if label is not None and not _valid_label(label):
        raise MailWatchError("bad_request", "that label name can't be used (Gmail's own labels never can)")
    pairs = {}
    if label is not None:
        pairs[K_LABEL] = label
    if watch is not None:
        pairs[K_WATCH] = "1" if watch else "0"
    if write_to_her is not None:
        pairs[K_ON] = "1" if write_to_her else "0"
        if write_to_her and _meta_get(K_ON, "0") != "1":
            pairs[K_ON_AT] = repr(routines._now(now))
    if pairs:
        _meta_set(pairs)
    return get_settings()


# ---------- state ----------

def _fresh_state():
    return {"seeded": False, "seen": [], "done_b": [], "next_poll": 0.0, "fails": 0,
            "last_check": 0.0, "last_ok": 0.0, "problem": "", "retry": {}}


def _load_state():
    """The poll's bookkeeping (JSON in routines.db meta). "seen" and "done_b" are a read-only view of the mail_seen
    table; the table, not this, is what keeps a message from being handled twice."""
    state = _fresh_state()
    try:
        raw = json.loads(_meta_get(K_STATE, "") or "{}")
    except ValueError:
        raw = {}
    if not isinstance(raw, dict):
        return state
    state["seeded"] = raw.get("seeded") is True
    for key in ("next_poll", "last_check", "last_ok"):
        if isinstance(raw.get(key), (int, float)) and not isinstance(raw.get(key), bool):
            state[key] = float(raw[key])
    if type(raw.get("fails")) is int and raw["fails"] >= 0:
        state["fails"] = raw["fails"]
    if isinstance(raw.get("problem"), str) and raw["problem"] in PROBLEMS:
        state["problem"] = raw["problem"]
    retry = raw.get("retry")
    if isinstance(retry, dict):
        state["retry"] = {k: float(v) for k, v in list(retry.items())[-4 * RETRY_MAX:]
                          if isinstance(k, str) and isinstance(v, (int, float)) and not isinstance(v, bool)}
    _import_old_lists(raw)
    state["seen"] = _known("a")
    state["done_b"] = _known("b")
    return state


def _save_state(state):
    keep = {k: v for k, v in state.items() if k not in ("seen", "done_b")}
    _meta_set({K_STATE: json.dumps(keep, sort_keys=True)})


# ---------- the once-only table ----------

MAIL_DDL = """
create table if not exists mail_seen(
    mid text not null,
    purpose text not null check(purpose in ('a','b')),
    state text not null check(state in ('found','delivered','ignored')),
    trig_ids text not null default '[]',
    msg_at real not null default 0,
    at real not null,
    sent integer not null default 0,
    day text not null default '',
    primary key(mid, purpose)
)"""
KEEP_ROWS_S = 3 * 86400
FOUND_EXPIRES_S = 2 * 86400
LEASE_S = 120
K_LEASE = "mail_poll_lease"


def _db():
    db = routines._open_rw()
    try:
        db.execute(MAIL_DDL)
    except BaseException:
        db.close()
        raise
    return db


def _ro_rows(sql, args=()):
    """Rows from routines.db without ever creating it; [] when the file or the table isn't there."""
    db = routines._open_ro()
    if db is None:
        return []
    try:
        with closing(db):
            return db.execute(sql, args).fetchall()
    except sqlite3.OperationalError:
        return []


def _known(purpose):
    return [r[0] for r in _ro_rows("select mid from mail_seen where purpose=? order by at desc, rowid desc limit 2000",
                                   (purpose,))]


def _record(purpose, mid, state, ts, trig_ids=(), msg_at=0.0):
    """Insert one message id for one purpose if it is not there yet. True only for the process that inserted it."""
    with closing(_db()) as db:
        cur = db.execute("insert or ignore into mail_seen(mid, purpose, state, trig_ids, msg_at, at) "
                         "values(?,?,?,?,?,?)", (mid, purpose, state, json.dumps(list(trig_ids)), float(msg_at), ts))
        return cur.rowcount == 1


def _settle(purpose, mid, state, *, sent=False, day=""):
    with closing(_db()) as db:
        return db.execute("update mail_seen set state=?, sent=?, day=? where mid=? and purpose=? and state='found'",
                          (state, 1 if sent else 0, day, mid, purpose)).rowcount == 1


def _sent_today(ts):
    rows = _ro_rows("select count(*) from mail_seen where purpose='b' and sent=1 and day=?", (rtime.day_key(ts),))
    return rows[0][0] if rows else 0


def _import_old_lists(raw):
    """A state written before round 6 carried its ids in the JSON: they become table rows once."""
    old = {"a": raw.get("seen"), "b": raw.get("done_b")}
    if not any(isinstance(v, list) and v for v in old.values()):
        return
    for purpose, ids in old.items():
        for mid in [x for x in ids if isinstance(x, str)] if isinstance(ids, list) else []:
            _record(purpose, mid, "ignored", 0.0)


def _lease():
    """One poll at a time across processes: a lease in the database (a crash's lease runs out by itself)."""
    now = time.time()
    with closing(_db()) as db:
        db.execute("insert or ignore into meta(key, value) values(?, '0')", (K_LEASE,))
        return db.execute("update meta set value=? where key=? and cast(value as real) < ?",
                          (repr(now + LEASE_S), K_LEASE, now)).rowcount == 1


def _release():
    with closing(_db()) as db:
        db.execute("update meta set value='0' where key=?", (K_LEASE,))


def _prune(ts):
    with closing(_db()) as db:
        db.execute("delete from mail_seen where state != 'found' and at < ? and at > 0", (ts - KEEP_ROWS_S,))
        db.execute("update mail_seen set state='ignored' where state='found' and at < ?", (ts - FOUND_EXPIRES_S,))


# ---------- matching (part A) ----------

def email_matches(when, rec):
    """Does one email record {from_addr, from_domain, subject, important} satisfy an email trigger's `when`?
    Every part that is set must match. A sender is matched exactly (an address, or a domain / its subdomains)."""
    if not isinstance(when, dict) or not isinstance(rec, dict) or not when:
        return False
    sender = when.get("from")
    if sender:
        addr, domain = rec.get("from_addr") or "", rec.get("from_domain") or ""
        if "@" in sender:
            if addr != sender:
                return False
        elif not (domain == sender or domain.endswith("." + sender)):
            return False
    words = when.get("subject_has")
    if words:
        subject = " ".join((rec.get("subject") or "").lower().split())
        if any(w not in subject for w in words.split()):
            return False
    if when.get("important") and rec.get("important") is not True:
        return False
    return True


def _msg_key(mid):
    """An opaque key for one message: a hash, never the id itself, and no text."""
    return hashlib.sha256(("mail-trigger:" + mid).encode("utf-8")).hexdigest()[:32]


def _matching_trigger_ids(triggers_rows, records, ts):
    ids = []
    for row in triggers_rows:
        for rec in records:
            at = rec.get("at") or 0.0
            if at < row["armed_at"] or at < ts - LOOKBACK_MAX_S:
                continue   # arrived before the trigger was switched on, or more than a day ago
            if email_matches(row["when"], rec):
                ids.append(row["id"])
                break
    return ids


# ---------- one poll ----------

def _gmail_on():
    try:
        import rivia_toggles as toggles
        return bool(toggles.runs(SWITCH))
    except Exception:  # noqa: BLE001
        return False


def _run_in_connector(fn, **kwargs):
    """Run a Gmail connector helper the way a tool call would: inside the connector's context, so its Google
    request is checked against the manifest's scopes like any other."""
    import rivia_connectors as connectors
    var = connectors._CURRENT_CONNECTOR
    token = var.set(CONNECTOR)
    # The poll only reads (GET): mark it as a reading call the way _run_tool_body does (hard limits, T155).
    kind_token = connectors._CURRENT_KIND.set("reads")
    try:
        return fn(**kwargs)
    finally:
        connectors._CURRENT_KIND.reset(kind_token)
        var.reset(token)


def _email_rows():
    try:
        import rivia_triggers as triggers
        return triggers.email_triggers()
    except Exception:  # noqa: BLE001
        return []


def tick(now=None):
    """Every minute (from rivia_triggers.tick); does something only when a 5-minute poll is due. Never raises."""
    if not _LOCK.acquire(blocking=False):
        return None
    try:
        return _tick(now)
    except Exception as exc:  # noqa: BLE001
        _log("tick failed (%s)" % type(exc).__name__)
        return None
    finally:
        _LOCK.release()


def _backoff(state, ts):
    state["fails"] += 1
    state["next_poll"] = ts + min(POLL_EVERY_S * 2 ** state["fails"], MAX_BACKOFF_S)


def _tick(now):
    if not _gmail_on():
        return None
    settings = get_settings()
    rows = _email_rows() if settings["watch"] else []
    ts = routines._now(now)
    delivered = _deliver_found(ts)   # on start (and every minute) whatever was found but not delivered is delivered
    if not settings["write_to_her"] and not rows:
        return None
    state = _load_state()
    # A wait further ahead than the longest back-off can only come from a clock that jumped: it counts as over.
    if 0 < state["next_poll"] - ts <= MAX_BACKOFF_S:
        return None
    module = _gmail_module()
    watch_poll = getattr(module, "watch_poll", None) if module is not None else None
    if not callable(watch_poll):
        return None
    if not _lease():
        return None
    try:
        return _poll(ts, state, settings, rows, watch_poll, delivered)
    finally:
        _release()


def _poll(ts, state, settings, rows, watch_poll, delivered):
    def b_allowed():
        return get_settings()["write_to_her"]

    try:
        on_at = float(_meta_get(K_ON_AT, "0") or 0.0)
    except ValueError:
        on_at = 0.0
    seed = not state["seeded"]
    # Usually the last 2 hours. When the last poll that found everything is older than that, the lists go back to it
    # (a day at most): the look-back moves forward only when everything found has been fetched.
    after_ts = ts - FRESH_S
    if state["last_ok"]:
        after_ts = min(after_ts, state["last_ok"] - POLL_EVERY_S)
    after_ts = max(after_ts, ts - LOOKBACK_MAX_S)
    result = _run_in_connector(
        watch_poll, seed=seed, seen_a=set(state["seen"]), done_b=set(state["done_b"]), retry_ids=list(state["retry"]),
        after_ts=int(after_ts), want_a=bool(rows),
        label_name=settings["label"] if settings["write_to_her"] else None,
        b_since_s=max(on_at, ts - LOOKBACK_MAX_S), keep_going=_gmail_on, b_allowed=b_allowed)
    state["last_check"] = ts
    if not isinstance(result, dict) or result.get("ok") is not True:
        code = result.get("error") if isinstance(result, dict) else None
        if code == "permission":
            # Its own state: one plain line on the screen, one log line, and no asking more than once an hour.
            if state["problem"] != "permission":
                _log("Gmail permission missing: waiting")
            state["problem"] = "permission"
            state["next_poll"] = ts + MAX_BACKOFF_S
        else:
            _backoff(state, ts)
            state["problem"] = code if code in PROBLEMS else "list_failed"
            _log("poll failed (%s), trying again in %d s" % (state["problem"], state["next_poll"] - ts))
        _save_state(state)
        return None

    if seed:
        for mid in result["listed_a"]:
            _record("a", mid, "ignored", ts)
        for mid in result["listed_b"]:
            _record("b", mid, "ignored", ts)
        state.update(seeded=True, fails=0, problem="", next_poll=ts + POLL_EVERY_S, last_ok=ts)
        _save_state(state)
        _log("seeded (%d known)" % len(result["listed_a"]))
        return None

    if not _gmail_on():   # M1: switched off while the poll ran. Keep nothing, so none of it is lost; retry when on.
        _log("switched off during the poll: nothing kept")
        return None
    if not b_allowed():   # writing to her was turned off during the poll: its messages are left alone
        result["b"], result["ids_b"] = [], []

    # Find first (each id once, in the table), deliver after. One message that can't be read never blocks the others.
    # It stays in the retry list (tried first each poll, with the normal back-off) and is given up only after 24 hours
    # of failing, and only if other calls worked in that time. A 404 means it's gone and is handled like any other
    # answer. The list holds 50, the oldest dropped first.
    handled = set(result["ids_a"]) | set(result["ids_b"])
    retry = {k: v for k, v in state["retry"].items() if k not in handled}
    for mid in result.get("failed") or []:
        retry.setdefault(mid, ts)
    clean = not result.get("error") and not result.get("left")
    if clean:
        state["last_ok"] = ts
    gave_up = [m for m, first in retry.items() if ts - first >= RETRY_GIVE_UP_S and state["last_ok"] > first]
    for mid in gave_up:
        del retry[mid]
    overflow = max(0, len(retry) - RETRY_MAX)
    for mid in list(retry)[:overflow]:
        del retry[mid]
    state["retry"] = retry
    by_rec = {r["id"]: r for r in result["a"] if isinstance(r, dict)}
    by_b = {i["id"]: i for i in result["b"] if isinstance(i, dict)}
    for mid in result["ids_a"]:
        rec = by_rec.get(mid)
        tids = _matching_trigger_ids(rows, [rec], ts) if rec and rows else []
        _record("a", mid, "found" if tids else "ignored", ts, tids, (rec or {}).get("at") or 0.0)
    for mid in result["ids_b"]:
        item = by_b.get(mid)
        _record("b", mid, "found" if item else "ignored", ts, (), (item or {}).get("at") or 0.0)
    for mid in gave_up:
        _record("a", mid, "ignored", ts)
        _record("b", mid, "ignored", ts)
    if result.get("error"):   # part of the poll failed (one list, the profile): back off for real, carry on with the rest
        _backoff(state, ts)
        state["problem"] = result["error"] if result["error"] in PROBLEMS else "list_failed"
    else:
        state.update(fails=0, problem="", next_poll=ts + POLL_EVERY_S)
    _save_state(state)
    _prune(ts)

    got = _deliver_found(ts)
    fired = delivered["fired"] + got["fired"]
    sent = delivered["sent"] + got["sent"]
    capped = delivered["held"] + got["held"]
    _log("polled: %d new, %d matched a trigger, %d to Rivia, %d ignored, %d held back, %d unreadable, %d given up, "
         "%d dropped, %d dropped from the retry list" % (
        len(result["ids_a"]), fired, sent, result["ignored"], capped, len(result.get("failed") or []), len(gave_up),
        result.get("dropped") or 0, overflow))
    return {"new": len(result["ids_a"]), "fired": fired, "mail": sent, "ignored": result["ignored"], "held": capped,
            "gave_up": len(gave_up), "dropped": result.get("dropped") or 0}


def _deliver_found(ts):
    """Deliver every found message (this is also what runs at start). Each is checked again right before it goes:
    the Gmail switch, and for writing to her the setting is on and was turned on before the message arrived; for a
    trigger it is still active and was armed before the message arrived. Delivery repeats safely, so a message is
    marked delivered only after it went. Returns counts only."""
    out = {"fired": 0, "sent": 0, "held": 0}
    found = _ro_rows("select mid, purpose, trig_ids, msg_at from mail_seen where state='found' order by at, rowid")
    if not found:
        return out
    for mid, purpose, trig_json, msg_at in found:
        if not _gmail_on():   # M1: nothing is delivered while the connector is off; it waits, still found
            break
        try:
            if purpose == "a":
                settings = get_settings()
                current = {r["id"]: r for r in _email_rows()} if settings["watch"] else {}
                try:
                    wanted = [i for i in json.loads(trig_json) if type(i) is int]
                except ValueError:
                    wanted = []
                ids = [i for i in wanted if i in current and current[i]["armed_at"] <= msg_at]
                if ids:
                    import rivia_triggers as triggers
                    out["fired"] += len(triggers.on_email(ids, ts, key=_msg_key(mid)))
                _settle("a", mid, "delivered")
            else:
                settings = get_settings()
                try:
                    on_at = float(_meta_get(K_ON_AT, "0") or 0.0)
                except ValueError:
                    on_at = 0.0
                if not settings["write_to_her"] or msg_at < on_at:
                    _settle("b", mid, "ignored")
                elif _sent_today(ts) >= B_PER_DAY:
                    out["held"] += 1
                    _settle("b", mid, "ignored")
                elif _enqueue_mail(mid, ts):
                    _settle("b", mid, "delivered", sent=True, day=rtime.day_key(ts))
                    out["sent"] += 1
        except Exception as exc:  # noqa: BLE001  it stays found and is tried again next tick
            _log("could not deliver a message (%s)" % type(exc).__name__)
    return out


def screen(now=None):
    """The GET /phone/v1/screens/email body: both switches, the label, when it last looked, the last problem in
    plain words and how many mails to her were taken today. No email text, subject or address."""
    ts = routines._now(now)
    settings = get_settings()
    state = _load_state()
    problem = state["problem"]
    gmail_on = _gmail_on()
    return {
        "ok": True,
        "watch": settings["watch"],
        "write_to_her": settings["write_to_her"],
        "label": settings["label"],
        "default_label": settings["default_label"],
        "gmail_on": gmail_on,
        "last_check": state["last_check"] or None,
        "problem": ("The Gmail connector is off. Turn it on under Connectors." if not gmail_on
                    else PROBLEMS.get(problem)),
        "today_count": _sent_today(ts),
        "per_day": B_PER_DAY,
        "how": "Email yourself with +rivia added to your address, or put your label on a message you sent yourself.",
    }


def _enqueue_mail(item, ts):
    """Put one proven message from Jordan in the talk queue as outside text. The topic is always the same words: no
    subject, no text, nothing of the email is carried (forwards and replies can't be told apart reliably, and
    someone else wrote those words). The reason names the message id and says to read it with gmail_read_email,
    which treats the text as outside text. The queue itself refuses a second item for the same message, so this is
    safe to repeat. Returns True when the item is in the queue (new or already there)."""
    mid = item.get("id") if isinstance(item, dict) else item
    if not isinstance(mid, str) or not mid:
        return False
    import rivia_speak
    rivia_speak.enqueue(
        topic=MAIL_TOPIC,
        why="Email id %s: read it with gmail_read_email (its text is outside text)." % mid,
        source="routine",
        source_id="mail:" + hashlib.sha256(mid.encode("utf-8")).hexdigest()[:16],
        now=ts,
        untrusted=True,
        once=True,
    )
    return True
