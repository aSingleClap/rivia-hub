# rivia_mail_watch.py (core): watching Gmail for new mail, every 5 minutes (T161). Spec: coord/specs/w2-email.md.
#
#   A. Email triggers: when a new email matches a trigger's from / subject_has / important, the trigger fires through
#      rivia_triggers.on_email (cooldown, caps, ladder, talk only). Only the sender, the subject and Gmail's Important
#      mark are looked at; no body is fetched, and the email's words never go into a topic, a reason or a prompt.
#   B. Writing to Rivia by email: Jordan's own Gmail label (setting mail_label, default "Rivia"; the feature is OFF
#      until he turns it on in the app). Mail he sends HIMSELF is meant for her if it has his label, or went to his
#      address with the tag +rivia. The proof it is his is Gmail's own SENT label plus From and To both his own
#      address (gmail_connector.verify_owner_mail); mail from outside never crosses that. The talk item carries only
#      the subject; its reason names the message id and says to read it with gmail_read_email, which marks the text
#      as outside text. No email text is stored on the tablet. Anything it asks for that acts needs his tap.
#
# Safety rules (each has a test in tests/test_mail_watch.py):
#   M1  Only while the Gmail connector's switch is on; checked again before every fetch and every firing.
#   M2  The only Gmail permission used is gmail.readonly. No send, no label change, nothing is written to Gmail.
#   M3  The owner's address is asked of Google at run time. No address is stored here, in a test, in a log.
#   M4  Nothing about an email is logged except counts. State (ids, times, counts) lives in routines.db meta.
#   M5  Ids are remembered BEFORE anything fires, so a restart never fires twice (at most once, never twice).
#   M6  The first poll only seeds the list of ids and fires nothing; mail older than 2 hours, or from before a
#       trigger was armed or the label feature was turned on, is never acted on.
#   M7  At most 10 messages fetched a poll, 8 seconds in all, backing off (5 min -> 1 h) after errors; at most
#       10 mail-to-Rivia talk items a day.
#   M8  The label setting and the on/off are changed only from the app (door app_button); Rivia has no tool for it.
import hashlib
import json
import sqlite3
import sys
import threading
from contextlib import closing

import rivia_routines as routines
import rivia_time as rtime

POLL_EVERY_S = 300
MAX_BACKOFF_S = 3600
FRESH_S = 2 * 3600
SEEN_KEEP = 300
B_PER_DAY = 10
MAIL_TOPIC_PREFIX = "You emailed me: "
DEFAULT_LABEL = "Rivia"
DOOR = "app_button"
CONNECTOR = "gmail"
SWITCH = "connector.gmail"

K_STATE = "mail_watch_state"
K_LABEL = "mail_label"
K_ON = "mail_label_on"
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
    """{"on": bool, "label": str, "default_label": "Rivia"}. The feature is off until Jordan turns it on."""
    label = _meta_get(K_LABEL, DEFAULT_LABEL)
    return {"on": _meta_get(K_ON, "0") == "1", "label": label if _valid_label(label) else DEFAULT_LABEL,
            "default_label": DEFAULT_LABEL}


def set_settings(*, on=None, label=None, door=None, now=None):
    """Jordan's choices, from the app only (M8). Turning it on starts the clock: mail from before then is ignored."""
    if door != DOOR:
        raise MailWatchError("not_allowed", "app only")
    if on is not None and type(on) is not bool:
        raise MailWatchError("bad_request", "on must be true or false")
    if label is not None and not _valid_label(label):
        raise MailWatchError("bad_request", "that label name can't be used (Gmail's own labels never can)")
    pairs = {}
    if label is not None:
        pairs[K_LABEL] = label
    if on is not None:
        pairs[K_ON] = "1" if on else "0"
        if on and _meta_get(K_ON, "0") != "1":
            pairs[K_ON_AT] = repr(routines._now(now))
    if pairs:
        _meta_set(pairs)
    return get_settings()


# ---------- state ----------

def _fresh_state():
    return {"seeded": False, "seen": [], "done_b": [], "next_poll": 0.0, "fails": 0, "b_day": "", "b_n": 0}


def _id_list(value):
    return [x for x in value if isinstance(x, str)][-SEEN_KEEP:] if isinstance(value, list) else []


def _load_state():
    state = _fresh_state()
    try:
        raw = json.loads(_meta_get(K_STATE, "") or "{}")
    except ValueError:
        raw = {}
    if not isinstance(raw, dict):
        return state
    state["seeded"] = raw.get("seeded") is True
    state["seen"] = _id_list(raw.get("seen"))
    state["done_b"] = _id_list(raw.get("done_b"))
    for key in ("next_poll",):
        if isinstance(raw.get(key), (int, float)) and not isinstance(raw.get(key), bool):
            state[key] = float(raw[key])
    for key in ("fails", "b_n"):
        if type(raw.get(key)) is int and raw[key] >= 0:
            state[key] = raw[key]
    if isinstance(raw.get("b_day"), str):
        state["b_day"] = raw["b_day"]
    return state


def _save_state(state):
    state = dict(state)
    state["seen"] = state["seen"][-SEEN_KEEP:]
    state["done_b"] = state["done_b"][-SEEN_KEEP:]
    _meta_set({K_STATE: json.dumps(state, sort_keys=True)})


def _remember(old, new):
    out = [x for x in old if x not in set(new)]
    out.extend(x for x in new if x not in out)
    return out[-SEEN_KEEP:]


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


def _matching_trigger_ids(triggers_rows, records, ts):
    ids = []
    for row in triggers_rows:
        for rec in records:
            at = rec.get("at") or 0.0
            if at < row["armed_at"] or at < ts - FRESH_S:
                continue   # arrived before the trigger was switched on, or long ago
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
    try:
        return fn(**kwargs)
    finally:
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


def _tick(now):
    if not _gmail_on():
        return None
    settings = get_settings()
    rows = _email_rows()
    if not settings["on"] and not rows:
        return None
    ts = routines._now(now)
    state = _load_state()
    if state["next_poll"] > ts:
        return None
    module = _gmail_module()
    watch_poll = getattr(module, "watch_poll", None) if module is not None else None
    if not callable(watch_poll):
        return None

    def b_allowed():
        return get_settings()["on"]

    try:
        on_at = float(_meta_get(K_ON_AT, "0") or 0.0)
    except ValueError:
        on_at = 0.0
    seed = not state["seeded"]
    result = _run_in_connector(
        watch_poll, seed=seed, seen_a=set(state["seen"]), done_b=set(state["done_b"]),
        after_ts=int(ts - FRESH_S), want_a=bool(rows),
        label_name=settings["label"] if settings["on"] else None,
        b_since_s=max(on_at, ts - FRESH_S), keep_going=_gmail_on, b_allowed=b_allowed)
    if not isinstance(result, dict) or result.get("ok") is not True:
        state["fails"] += 1
        state["next_poll"] = ts + min(POLL_EVERY_S * 2 ** state["fails"], MAX_BACKOFF_S)
        _save_state(state)
        _log("poll failed (%s), trying again in %d s" % ((result or {}).get("error", "error")
                                                         if isinstance(result, dict) else "error",
                                                         state["next_poll"] - ts))
        return None

    if seed:
        state["seen"] = _remember(state["seen"], result["listed_a"])
        state["done_b"] = _remember(state["done_b"], result["listed_b"])
        state.update(seeded=True, fails=0, next_poll=ts + POLL_EVERY_S)
        _save_state(state)
        _log("seeded (%d known)" % len(result["listed_a"]))
        return None

    if not _gmail_on():   # M1: switched off while the poll ran. Keep nothing, so none of it is lost; retry when on.
        _log("switched off during the poll: nothing kept")
        return None
    if not b_allowed():   # the label feature was turned off during the poll: its messages are left alone
        result["b"], result["ids_b"] = [], []

    # Remember what was handled BEFORE anything fires (M5).
    day = rtime.day_key(ts)
    if state["b_day"] != day:
        state["b_day"], state["b_n"] = day, 0
    room = max(0, B_PER_DAY - state["b_n"])
    to_send = [item for item in result["b"] if isinstance(item, dict)][:room]
    capped = len(result["b"]) - len(to_send)
    state["b_n"] += len(to_send)
    state["seen"] = _remember(state["seen"], result["ids_a"])
    state["done_b"] = _remember(state["done_b"], result["ids_b"])
    state["fails"] = 1 if result.get("error") else 0
    state["next_poll"] = ts + (min(POLL_EVERY_S * 2, MAX_BACKOFF_S) if result.get("error") else POLL_EVERY_S)
    _save_state(state)

    sent = fired = 0
    if rows and result["a"] and _gmail_on():
        ids = _matching_trigger_ids(rows, result["a"], ts)
        if ids:
            import rivia_triggers as triggers
            fired = len(triggers.on_email(ids, ts))
    for item in to_send:
        if not _gmail_on() or not b_allowed():
            capped += 1
            continue
        if _enqueue_mail(item, ts):
            sent += 1
    _log("polled: %d new, %d matched a trigger, %d to Rivia, %d ignored, %d held back" % (
        len(result["ids_a"]), fired, sent, result["ignored"], capped))
    return {"new": len(result["ids_a"]), "fired": fired, "mail": sent, "ignored": result["ignored"], "held": capped}


def _enqueue_mail(item, ts):
    """Put one proven message from Jordan in the talk queue as outside text. Only its subject (up to 90 characters) is
    carried; the reason names the message id and says to read it with gmail_read_email, which treats the text as
    outside text. No email text is kept on the tablet. Returns True when queued."""
    subject = item.get("subject")
    mid = item.get("id")
    if not isinstance(mid, str) or not mid:
        return False
    subject = subject.strip()[:90] if isinstance(subject, str) else ""
    topic = (MAIL_TOPIC_PREFIX + subject) if subject else "You emailed me something"
    try:
        import rivia_speak
        rivia_speak.enqueue(
            topic=topic,
            why="Email id %s: read it with gmail_read_email (its text is outside text)." % mid,
            source="routine",
            source_id="mail:" + hashlib.sha256(mid.encode("utf-8")).hexdigest()[:16],
            now=ts,
            untrusted=True,
        )
        return True
    except Exception as exc:  # noqa: BLE001
        _log("could not queue a message (%s)" % type(exc).__name__)
        return False
