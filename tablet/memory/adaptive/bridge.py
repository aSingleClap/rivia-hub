"""Opt-in server integration for the adaptive memory engine. No test paths or fixtures."""
from collections import OrderedDict
from contextlib import closing
from pathlib import Path
from threading import Lock
import re
import sqlite3
import time

import rivia_store
from . import growth, semantics
from .screen import Memory, digest
from .continuity import stamp, units

COMMAND="[memory control]"
PRIVATE="[private turn]"
_PENDING=OrderedDict()
_LOCK=Lock()

def enabled():
    try:
        import rivia_toggles as toggles
        return toggles.runs("l9.adaptive")
    except Exception:
        return False

def folder(create=False):
    root=Path(rivia_store.rivia_dir())
    path=root/".adaptive"
    if path.is_symlink(): raise ValueError("invalid memory directory")
    if create: path.mkdir(mode=0o700,parents=True,exist_ok=True)
    if not path.exists(): return None
    if not path.is_dir() or path.stat().st_mode & 0o077: raise ValueError("memory directory must be private")
    for name in ("state.sqlite","mask.sqlite"):
        target=path/name
        if target.is_symlink() or (target.exists() and target.stat().st_nlink!=1):
            raise ValueError("unexpected database link")
    return path

def _markers(ids,write=False):
    """Keep hashed IDs only. Explicitly masked conversations survive restarts and opt-out."""
    path=folder(create=write)
    if not path or (not write and not (path/"mask.sqlite").exists()): return set()
    with closing(sqlite3.connect(path/"mask.sqlite",timeout=8)) as db, db:
        db.execute("create table if not exists masks(id text primary key) without rowid")
        values=[(kind,digest(kind,value)) for kind,value in ids.items() if isinstance(value,str) and value]
        if write:
            db.executemany("insert or ignore into masks values(?)",[(v,) for _,v in values])
        return {k for k,v in values if db.execute("select 1 from masks where id=?",(v,)).fetchone()}

def private(mid,chat=None):
    return bool(_markers(dict(private=mid,thread=chat)))

def _command(mid,text=None):
    # The native day log receives a placeholder, never the instruction. Hold the
    # instruction only between the two phone calls, in this single server process.
    now=time.monotonic()
    token=(rivia_store.rivia_dir(),mid)
    with _LOCK:
        while _PENDING and next(iter(_PENDING.values()))[0]<now-90:
            _PENDING.popitem(last=False)
        if text is not None:
            _PENDING[token]=(now,text)
            _PENDING.move_to_end(token)
            if len(_PENDING)>256: _PENDING.popitem(last=False)
        return _PENDING.get(token,(None,None))[1]

def _recalled_reply(body,chat):
    """Android gives replies their own IDs and may deliver them out of order.
    Look up the preceding user ID in this chat at the reply time, never the
    newest message globally. Only IDs are read. An unavailable source in a
    chat with recalled evidence is unsafe to copy into the ordinary log.
    """
    import rivia_memory as memory, rivia_reading as reading
    try:
        at=reading.trust_ms(body.get("at"),time.time())
        if at is None: return True
        with closing(memory.today_open()) as con:
            row=con.execute("select message_id,at from events where kind='message' and chat_id=? and at<=? "
                            "order by at desc,id desc limit 1",(chat,at)).fetchone()
        # The outbox uses milliseconds. A new question can share a timestamp
        # with the previous reply, so a tie cannot safely identify its source.
        return not row or not row[0] or row[1]==at or bool(_markers(dict(served=row[0])))
    except (sqlite3.Error,OSError,OverflowError):
        return True

def _said(mid):
    """When he sent this message, from the day log: the phone's own time, kept through resends.
    Without a row it can't be shown to be newer than a forget, so it counts as older."""
    import rivia_memory as memory
    try:
        with closing(memory.today_open()) as con:
            row=con.execute("select at from events where kind='message' and message_id=?",(mid,)).fetchone()
        return row[0] if row else 0.
    except (sqlite3.Error,OSError):
        return 0.

def prepare(body,reply=False):
    if not isinstance(body,dict) or not isinstance(body.get("text"),str): return
    mid=body.get("message_id")
    chat=body.get("chat_id")
    if not isinstance(mid,str) or not mid or len(mid)>80: return
    masks=_markers(dict(private=mid,thread=chat,protected=mid,backfill=chat,recall_chat=chat))
    if "private" in masks or "thread" in masks:
        _markers(dict(private=mid,thread=chat),True)
        body["text"]=PRIVATE
        body.pop("reply_text",None)
        return
    if reply:
        if "protected" in masks:
            body["text"]=COMMAND
        elif "recall_chat" in masks and _recalled_reply(body,chat):
            _markers(dict(protected=mid),True)
            body["text"]=COMMAND
        return
    if "backfill" in masks or (enabled() and not chat):
        body.pop("reply_text",None)
    if not enabled(): return
    from rivia_memory_app import recall_on
    text=body["text"]
    if semantics.interpret(text,growth.METHODS).command:
        _markers(dict(protected=mid,backfill=chat),True)
        if recall_on(): _command(mid,text)
        body["text"]=COMMAND

# Fixed messages only. Never embed an untrusted value, a key or the contents of a deleted record.
RESULTS={
    "saved":"I saved that in adaptive memory.",
    "corrected":"I updated that in adaptive memory.",
    "forgotten":"I forgot that in adaptive memory.",
    "absent":"I found no matching entry in adaptive memory.",
    "unchanged":"I made no further change to adaptive memory.",
    "blocked":"That was marked forgotten, so I left it out of adaptive memory.",
    "rejected":"I couldn't save that in adaptive memory.",
    "conflict":"I saved the new detail, but the records disagree.",
}


def _projects():
    """The Projects screen's names and taps, so one project is spoken about once. Read only."""
    try:
        import rivia_projects
        return rivia_projects.identities()
    except Exception:
        return []

def project_words():
    """What he last said about each topic, for the Projects line (rivia_projects.settle). Read only."""
    path=folder() if enabled() else None
    if not path or not (path/"state.sqlite").exists(): return {}
    with Memory(path/"state.sqlite") as lab: return lab.words()

def context(his,mid,chat,now,room,record,delivery,result=None,*,channel="unknown",hides=None,live=False):
    """live: in a fast live call this comes after her answer and counts for the next one. So it never stands alone, and how to answer the
    message it was made for is left out; the app has her say the result afterwards."""
    if not enabled() or not his: return "",False
    from rivia_memory_app import recall_on
    if not recall_on(): return "",False
    if his==COMMAND:
        his=_command(mid)
        if not his: return "Memory command unavailable. Do not claim a saved change.",not live
    from rivia_memory import logging_on
    if not logging_on(): return "",False
    import rivia_speak, rivia_emotion_app, rivia_routines
    parsed=semantics.interpret(his,growth.METHODS,today=stamp(now))
    dated=parsed.day is not None
    path=folder(create=record)
    if not path or (not record and not (path/"state.sqlite").exists()): return "",dated
    presence=rivia_routines.get_presence(now=now) or {}
    quiet=rivia_emotion_app._delivery_quiet_now(now)
    busy=not presence or rivia_speak.may_speak(now,preview=True)["mode"]=="wait" or any(
        presence.get(k) for k in ("dnd","in_call","quiet_place"))
    stress=((rivia_emotion_app._delivery_style_row(now) or {}).get("him") or {})
    budget=max(0,min(room,1250))
    direct=not parsed.command and bool(re.search(r"\b(?:what|which|who|whose|where|when|remind|recall)\b",his,re.I))
    with Memory(path/"state.sqlite") as lab:
        lab.meet(_projects())
        lab.hides=hides
        text=lab.context(his,turn=mid if record else None,now=now,limit=max(0,budget-160) if budget>=450 else budget,delivery=delivery,
                         quiet=quiet,busy=busy,driving=rivia_speak._driving(now),
                         stressed=stress.get("stressed") or stress.get("worked_up"),channel=channel,
                         said=_said(mid) if parsed.command else now)
    # lab.context has committed. Only this request can report its result. Old
    # clients still get a short, authoritative confirmation in the memory text.
    for status,message in RESULTS.items():
        if record and "result:"+status in delivery:
            if result is not None: result.update(status=status,message=message)
            if live: return "",False
            return "The tablet processed this request. Reply exactly with this result.\n"+message,True
    isolate=dated and not live
    guide=""
    if live:
        pass
    elif "disputed" in delivery:
        isolate=True
        guide="Do not guess or name a disputed value. "
        guide+=("Ask the clarification above in a single sentence." if "clarify" in delivery
                else "Say the records disagree. Skip further questions.")
    elif dated and parsed.day and parsed.day!="9999-12-31" and not delivery.intersection({"user","reported","evidence"}):
        guide="There is no saved record for that date. Say so briefly. Do not invent history or substitute public events."
    elif "user" in delivery and direct:
        isolate=True
        guide="The user is the speaker. Address them as you. Copy the saved value verbatim, including all digits. Never take credit for their choice."
    elif "overload" in delivery:
        guide="Offer one practical step in plain words. Skip jokes and laughter. No string of tags."
    if guide and units(text)+units(guide)+1<=budget:
        text=(text+"\n"+guide).strip()
    if text and record:
        ids=dict(protected=mid,backfill=chat)
        if delivery.intersection({"user","reported","evidence"}):
            ids.update(served=mid,recall_chat=chat)
        _markers(ids,True)
    return text,isolate

def standing(now,hides=None):
    """For a live call: every fact and note that nobody disputes, newest first, as lines "topic: value (from, date)". Read only."""
    path=folder() if enabled() else None
    if not path or not (path/"state.sqlite").exists(): return []
    with Memory(path/"state.sqlite") as lab:
        rows=[e for e in lab.entries(now) if e[0]!="question"]
        facts=[topic for family,topic,*_ in rows if family=="fact"]
        return [f"- {topic}: {value} ({origin}, {stamp(at)})"
                for family,topic,value,at,origin,*_ in sorted(rows,key=lambda e:-e[3])
                if (family!="fact" or facts.count(topic)==1) and not (hides and hides(f"{topic} {value}"))]

def review(body,now):
    if not enabled() or not isinstance(body,dict): return
    from rivia_memory_app import recall_on
    from rivia_memory import logging_on
    if not recall_on() or not logging_on(): return
    mid=body.get("message_id")
    text=body.get("text")
    if not isinstance(text,str) or text in (PRIVATE,COMMAND) or not mid: return
    if private(mid,body.get("chat_id")): return
    path=folder()
    if not path or not (path/"state.sqlite").exists(): return
    with Memory(path/"state.sqlite") as lab:
        urgent=lab.db.execute("select 1 from serious_events where event=? and at between ? and ?",
                              (mid,now-86400,now)).fetchone()
        # Older clients omit channel. Only explicitly written replies can leak voice tags.
        channel=body.get("channel")
        lab.reflect(mid,text,channel=channel if channel in ("text","voice") else "unknown",
                    serious=bool(urgent),at=now)

def forget(gone):
    """After a night that went well the day log is cleared, and his plain "forget about ..." with it (rivia_memory.forgotten).
    What surely is what he asked her to forget goes here for good: said before he asked, with every word he named it by."""
    from rivia_memory import _roots as roots
    path=folder() if enabled() else None
    if not gone.requests or not path or not (path/"state.sqlite").exists(): return
    def surely(kind,text,at):
        own,kind=roots(text),roots("project "+kind)
        # In "the note about the vase", "note" has the root of "not", so it isn't in said. It only fits an entry that is one.
        return any(at<r["at"] and r["any"]&r["said"]&own and r["said"]<=own|kind and r["any"]-r["said"]<=kind
                   for r in gone.requests)
    with Memory(path/"state.sqlite") as lab:
        lab.meet(_projects())
        lab.forget_lines(surely)

def items(now):
    if not enabled(): return [],[]
    path=folder()
    if not path or not (path/"state.sqlite").exists(): return [],[]
    with Memory(path/"state.sqlite") as lab: return lab.screen(now)

def change(body,now):
    path=folder() if enabled() else None
    status=404
    if path and (path/"state.sqlite").is_file():
        with Memory(path/"state.sqlite") as lab:
            status=lab.change(body["id"],body["action"],body.get("text"),now)
    if status==200: return 200,dict(ok=True,id=body["id"],action=body["action"])
    if status==400: return 400,dict(ok=False,code="bad_value",error="Unsafe or invalid memory value")
    return 404,dict(ok=False,code="unknown",error="Refresh the memory screen")
