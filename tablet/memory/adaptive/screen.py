"""Existing app-only Memory screen. Opaque, negative Android Ints name revisions."""
import hashlib
import json
from .continuity import Lab, clean, key, stamp

def digest(*values):
    return hashlib.sha256(json.dumps(values,ensure_ascii=False,separators=(",",":")).encode()).hexdigest()

class Memory(Lab):
    def __init__(self,path):
        super().__init__(path)
        self.db.executescript("""
            create table if not exists screen_ids(
                id integer primary key autoincrement, revision text unique not null);
            create table if not exists forgotten_facts(
                topic text primary key);
        """)

    def put(self,topic,value,origin,**options):
        with self.atomic():
            if self.db.execute("select 1 from forgotten_facts where topic=?",(key(topic),)).fetchone():
                return False
            return super().put(topic,value,origin,**options)

    def correct(self,topic,value,**options):
        clean(value)
        with self.atomic():
            self.db.execute("delete from forgotten_facts where topic=?",(key(topic),))
            return super().correct(topic,value,**options)

    def entries(self,now):
        facts={}
        for row in self.db.execute("select * from facts where at<=? and (until is null or until>?) order by at,origin",(now,now)):
            facts.setdefault((row["topic"],row["value"].casefold()),[]).append(row)
        for (topic,_),rows in facts.items():
            value=rows[-1]["value"]
            sources=", ".join(sorted({r["origin"] for r in rows}))
            yield ("fact",topic,value,rows[-1]["at"],sources,max(r["confidence"] for r in rows),
                   digest("fact",[tuple(r) for r in rows]))
        for topic,variants in self.consolidate(now).items():
            for note in variants:
                rows=[(ev,at) for ev,detail,at in self.db.execute(
                    "select event,detail,at from observations where topic=? and kind='note' and at<=? order by at,event",
                    (topic,now)) if detail.casefold()==note["value"].casefold()]
                yield ("note",topic,note["value"],rows[-1][1],"User",note["confidence"],
                       digest("note",topic,note["value"],rows))
        for topic,question,at in self.db.execute("select topic,question,at from unresolved where at<=?",(now,)):
            yield "question",topic,question,at,"User",1,digest("question",topic,question,at)

    def screen(self,now):
        memories,questions=[],[]
        with self.atomic():
            active=set()
            for family,topic,text,at,origin,confidence,revision in self.entries(now):
                active.add(revision)
                row=self.db.execute("select id from screen_ids where revision=?",(revision,)).fetchone()
                number=row[0] if row else self.db.execute("insert into screen_ids(revision) values(?)",(revision,)).lastrowid
                if number>2147483647: raise OverflowError("screen ID capacity")
                if family=="question":
                    questions.append(dict(id=-number,text=text,why=f"Open question for {topic}"))
                else:
                    memories.append(dict(id=-number,text=text,kind="Project "+family,about=topic,
                        happened=f"{topic} · {origin} · {stamp(at)}",confidence=confidence,created_at=at,last_used=None))
            stale=[(r,) for r, in self.db.execute("select revision from screen_ids") if r not in active]
            self.db.executemany("delete from screen_ids where revision=?",stale)
        return memories,questions

    def change(self,number,action,text,now):
        if type(number)!=int or not -2147483647<=number<0: return 404
        with self.atomic():
            row=self.db.execute("select revision from screen_ids where id=?",(-number,)).fetchone()
            if not row: return 404
            entry=next((e for e in self.entries(now) if e[-1]==row[0]),None)
            if not entry: return 404
            family,topic,old=entry[:3]
            if (family=="question")!=(action=="drop"): return 404
            if action=="edit":
                try: value=clean(text)
                except ValueError: return 400
                if family=="note" and ("?" in value or len(value)>140): return 400
            if family=="question":
                self.db.execute("delete from unresolved where topic=?",(topic,))
            elif family=="note":
                events=[(ev,) for ev,v in self.db.execute(
                    "select event,detail from observations where topic=? and kind='note'",(topic,))
                    if v.casefold()==old.casefold()]
                self.db.executemany("delete from observations where event=?",events)
                self.db.execute("delete from held where topic=?",("note:"+topic,))
                if action=="edit":
                    self.db.execute("insert into observations values(?,?,?,?,?,?)",
                                    ("screen-note:"+str(number),"note",topic,value,1,now))
            else:
                variants=[v for v, in self.db.execute("select distinct value from facts where topic=?",(topic,))
                          if v.casefold()==old.casefold()]
                for v in variants:
                    self.db.execute("delete from facts where topic=? and value=?",(topic,v))
                    fingerprint=hashlib.sha256(v.encode()).hexdigest()
                    self.db.execute("delete from edits where topic=? and value_hash=?",(topic,fingerprint))
                self.db.execute("delete from fact_terms where topic=?",(topic,))
                remaining=list(self.db.execute("select value from facts where topic=?",(topic,)))
                for v, in remaining: self._index_fact(topic,v)
                self.db.execute("delete from held where topic=?",(topic,))
                if action=="edit":
                    self.put(topic,value,"User",confidence=1,at=now)
                    self.db.execute("insert or ignore into corrected values(?)",(topic,))
                elif action=="forget" and not remaining:
                    self.db.execute("insert or ignore into forgotten_facts values(?)",(topic,))
                elif action=="delete" and not remaining:
                    self.db.execute("delete from corrected where topic=?",(topic,))
            self.db.execute("delete from screen_ids where id=?",(-number,))
            return 200
