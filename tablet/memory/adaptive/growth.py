"""Longitudinal models for the synthetic Rivia staging lab.

Only the user's constrained observations drive adaptation. Outputs are suggestions
for composing replies. No model can change its permissions through this layer.
"""
from collections import defaultdict, Counter
from datetime import datetime
import math
import re
import time
from . import semantics as language

SCHEMA = """
create table if not exists observations(
 event text primary key, kind text, topic text, detail text, result integer, at real
);
create index if not exists recent_obs on observations(at,topic);
create table if not exists links(
 a text, b text, at real, primary key(a,b)
);
create table if not exists unresolved(
 topic text primary key, question text, at real, shown real
);
create table if not exists reactions(
 topic text primary key, last_used real
);
create table if not exists character(
 field text primary key, value text
);
insert or ignore into character values
 ('name','Rivia'),('role','personal assistant'),('stance','evidence before agreement'),
 ('boundary','New capabilities and real actions still need approval.');
"""

METHODS = {
    "sketches":"diagrams","drawings":"diagrams","charts":"diagrams","pictures":"diagrams",
    "samples":"examples","checklists":"checklist","one step at a time":"one step at a time",
    "diagram":"diagrams","diagrams":"diagrams","visuals":"diagrams",
    "example":"examples","examples":"examples","worked examples":"examples",
    "step by step":"one step at a time","one step at a time":"one step at a time",
    "checklist":"checklist","a checklist":"checklist","lists":"checklist",
    "improvising":"improvising","a summary":"summary","summary":"summary",
    "a reminder":"reminder","reminder":"reminder","comparison":"comparison",
    "a comparison":"comparison","practice":"practice","prototyping":"prototyping",
}
METHOD_NAME=re.compile(r"\b(?:"+"|".join(map(re.escape,sorted(METHODS,key=len,reverse=True)))+r")\b")
TONE = {"frustrated":"steady", "overwhelmed":"steady", "rushed":"steady",
        "excited":"upbeat","okay now":"reset","back to normal":"reset"}

def matched(topic,words):
    tokens=c.topic_terms(topic)
    return bool(tokens) and tokens<=words

def iso(t):
    return c.stamp(t)

def effective_reports(rows):
    # A later report on the same method, task and local day supersedes an earlier one.
    return list({(r["topic"],r["detail"],iso(r["at"])):r for r in rows}.values())

def compare_trials(rows,first,second):
    """Within-day pairs only. Never extrapolate an unobserved causal effect."""
    observed=defaultdict(dict)
    for r in rows:
        observed[r["detail"]][iso(r["at"])]=r["result"]
    a,b=observed[first],observed[second]
    dates=a.keys() & b.keys()
    n=len(dates)
    if n<2:
        return "Too few matched days to compare. Suggest a small trial if useful."
    return (f"On {n} matched days, {first} helped on {sum(a[k] for k in dates)}/{n}, "
            f"{second} on {sum(b[k] for k in dates)}/{n}. A different outcome is uncertain. "
            "Observed differences cannot establish cause.")

def choose_method(rows,now):
    """One vote per day and method. Learned alternatives are observational."""
    by_day=defaultdict(list)
    for r in effective_reports(rows):
        by_day[(r["detail"],iso(r["at"]))].append(r)
    methods=defaultdict(list)
    for (name,_),group in by_day.items():
        # One day has unit weight even if the same method was tested in several projects.
        methods[name].append((max(r["at"] for r in group),sum(r["result"] for r in group)/len(group)))
    scored=[]
    for name,items in methods.items():
        mass=sum(math.exp2(-(now-at)/(35*c.DAY)) for at,_ in items)
        good=sum(rate*math.exp2(-(now-at)/(35*c.DAY)) for at,rate in items)
        score=(1+good)/(2+mass)
        scored.append(dict(method=name,score=round(score,3),days=len(items),
                           failed=sum(rate==0 for _,rate in items),weight=mass))
    return sorted(scored,key=lambda item:(-item["score"],item["method"]))

class Development:
    def predictions(self,words,now):
        """Use a matching part of the local day, requiring a clear, current majority."""
        def period(t):
            hour=datetime.fromtimestamp(t,c.LOCAL_ZONE).hour
            return "morning" if 5<=hour<12 else "afternoon" if 12<=hour<17 else "evening" if 17<=hour<23 else "night"
        part=period(now)
        def close(t):
            def hour(t):
                dt=datetime.fromtimestamp(t,c.LOCAL_ZONE)
                return dt.hour+dt.minute/60
            return abs((hour(t)-hour(now)+12)%24-12)<=3.5
        groups=defaultdict(dict)
        for k,v,t in self.db.execute("select topic,value,at from signals where family='routine' "
                                    "and at between ? and ? order by at,rowid",(now-21*c.DAY,now)):
            k=self._show(k)
            if matched(k,words) and (period(t)==part or close(t)):
                groups[k][(iso(t),period(t))]=v
        for k,group in groups.items():
            same=[v for (_,slot),v in group.items() if slot==part]
            if len(same)>=3:
                pool=same
                when=" in the "+part if part!="night" else " at night"
            else:
                # Nearby observations across noon or midnight get the same
                # majority and recency checks, with one vote per local day.
                pool=list(dict((d,v) for (d,_),v in group.items()).values())
                when=""
            # The last seven reporting days let a changed routine displace the old one.
            pool=pool[-7:]
            action,n=Counter(pool).most_common(1)[0]
            if n>=3 and n/len(pool)>=.7 and pool[-1]==action and "?" not in action:
                yield k,action,n,when

    def _erase_model(self,topic):
        self.db.execute("delete from links where a=? or b=?",(topic,topic))
        for table in ("observations","reactions","unresolved"):
            self.db.execute("delete from "+table+" where topic=?",(topic,))

    def _learn(self,text,event,now):
        s=text.strip()
        if not s: return
        def save(kind,topic,detail,result=1):
            if not self._blocked(topic):
                self.db.execute("insert or ignore into observations values(?,?,?,?,?,?)",
                                (event,kind,topic,detail,result,now))
        m=re.fullmatch(r"For ([\w -]{1,48}), ([\w -]{1,36}) (helped|failed)[.!]?",s,re.I)
        if m:
            method=METHODS.get(m[2].lower())
            if method: save("outcome",self._key(m[1]),method,int(m[3].lower()=="helped"))
            return
        m=(re.fullmatch(r"(link) ([\w -]{1,48}) to ([\w -]{1,48})\.?",s,re.I) or
           re.fullmatch(r"(unlink) ([\w -]{1,48}) from ([\w -]{1,48})\.?",s,re.I))
        if m:
            a,b=sorted((self._key(m[2]),self._key(m[3])))
            if a==b or self._blocked(a) or self._blocked(b): return
            if m[1].lower()=="link":
                self.db.execute("insert or replace into links values(?,?,?)",(a,b,now))
            else:
                self.db.execute("delete from links where a=? and b=?",(a,b))
            return
        m=re.fullmatch(r"Resolve ([\w -]{1,48})\.?",s,re.I)
        if m:
            self.db.execute("delete from unresolved where topic=?",(self._key(m[1]),))
            return
        m=re.fullmatch(r"(Joke|Open question) for ([\w -]{1,48}): (.{1,140})",s,re.I)
        if not m: return
        kind,k,v=m[1].lower(),self._key(m[2]),c.clean(m[3])
        if self._blocked(k): return
        if kind=="open question":
            if v.count("?")==1 and v.endswith("?"):
                self.db.execute("insert or replace into unresolved values(?,?,?,null)",(k,v,now))
        elif "?" not in v:
            save(kind,k,v)

    def _note_result(self,line,event,now,repeated,said):
        """Explicit note changes share the turn transaction and never edit project facts."""
        forget=re.fullmatch(r"Forget note for ([\w -]{1,48})[.!]?",line,re.I)
        if forget:
            if repeated: return "unchanged"
            return "forgotten" if self._clear_notes(self._key(forget[1])) else "absent"
        change=re.fullmatch(r"(Note|Correct note) for ([\w -]{1,48}): (.{1,140})",line,re.I)
        if not change or "?" in change[3]: return "rejected"
        k,v=self._key(change[2]),c.clean(change[3])
        if repeated:
            # Editing an existing turn may only change the single note it created, or move it to another topic.
            updated=self.db.execute("update observations set detail=?,at=? where event=? and kind='note' "
                                    "and topic=? and detail<>?",(v,now,event,k,v))
            if updated.rowcount: return "corrected"
            if not self.db.execute("select 1 from observations where event=? and kind='note' and topic<>?",
                                   (event,k)).fetchone(): return "unchanged"
            self._take_back(event)
        if self._blocked(k) and not self._reopen(k,said): return "blocked"
        replaced=change[1].lower()=="correct note" and self._clear_notes(k)
        self.db.execute("insert into observations values(?,?,?,?,?,?)",(event,"note",k,v,1,now))
        return "corrected" if replaced else "saved"

    def _clear_notes(self,k):
        removed=self.db.execute("delete from observations where topic=? and kind='note'",(k,)).rowcount
        self.db.execute("delete from held where topic=?",("note:"+k,))
        return removed

    def comfort(self,now):
        """Short-lived delivery continuity only, with explicit reset."""
        row=self.db.execute("select detail,at from observations where kind='tone' and at<=? "
                            "order by at desc,rowid desc limit 1",(now,)).fetchone()
        if not row: return "neutral",False
        age=now-row["at"]
        mode=TONE.get(row["detail"],"reset")
        if age>=1800 or mode=="reset": return "neutral",False
        load=age<600 and row["detail"] in ("overwhelmed","rushed")
        return ("settling" if age>=600 and mode=="steady" else mode),load

    def _recent(self,now):
        return [{**dict(r),"topic":self._show(r["topic"])} for r in self.db.execute(
            "select * from observations where at between ? and ? order by at,rowid",(now-360*c.DAY,now))
            if not self._hidden(r["at"],r["topic"],r["detail"])]

    def profile(self,now=None,rows=None):
        """Rebuild the user, relationship and self views from current evidence."""
        if now is None: now=time.time()
        if rows is None: rows=self._recent(now)
        outcomes=effective_reports(r for r in rows if r["kind"]=="outcome" and now-r["at"]<90*c.DAY)
        patterns=[]
        for m in choose_method(outcomes,now):
            by_topic=defaultdict(list)
            for r in outcomes:
                if r["detail"]==m["method"]: by_topic[r["topic"]].append(r["result"])
            topics={k for k,results in by_topic.items() if results[-1] and sum(results)*2>len(results)}
            if len(topics)>=2 and m["days"]>=3 and m["score"]>=.68 and m["weight"]>=1.7:
                patterns.append(dict(method=m["method"],days=m["days"],topics=len(topics),support=m["score"]))
        days={iso(r["at"]) for r in outcomes if r["result"]}
        recent={iso(r["at"]) for r in outcomes if r["result"] and now-r["at"]<45*c.DAY}
        level="familiar" if len(recent)>=4 else "developing" if len(days)>=2 else "new"
        issues=self.metrics(now)
        return {"user":{"methods":patterns},"relationship":{"level":level,"successful_days":len(days)},
                "self":{"identity":dict(self.db.execute("select field,value from character")),
                        "observed_issues":issues},"tone":self.comfort(now)[0]}

    def consolidate(self,now=None,rows=None):
        """Reversible roll-up. Removing evidence removes its downstream effect."""
        if now is None: now=time.time()
        if rows is None: rows=self._recent(now)
        values=defaultdict(lambda:defaultdict(list))
        for r in rows:
            if r["kind"]=="note":
                values[r["topic"]][r["detail"].casefold()].append(r)
        out={}
        for k,variants in values.items():
            candidates=[]
            for evidence in variants.values():
                # Promotion uses evidence preceding the last observation, so a note
                # keeps its earned tier throughout its lifetime without reviving stale history.
                last=evidence[-1]["at"]
                evidence=[r for r in evidence if last-r["at"]<180*c.DAY]
                days=len({iso(r["at"]) for r in evidence})
                age=(now-evidence[-1]["at"])/c.DAY
                tier,life,half=("working",1,1) if days==1 else ("intermediate",21,21) if days==2 else ("durable",180,90)
                strength=min(.96,.45+days*.15)*math.exp2(-age/half)
                if age<life:
                    candidates.append(dict(value=evidence[-1]["detail"],days=days,tier=tier,at=last,
                        confidence=round(strength,3),first=iso(evidence[0]["at"]),last=iso(evidence[-1]["at"])))
            if candidates: out[k]=candidates
        return out

    def _develop(self,q,words,groups,add,now,safe,style,explicit,parsed,mode,closed,overtaken):
        rows=self._recent(now)
        profile=self.profile(now,rows)
        curiosity=bool(re.search(r"\b(why|source|evidence|explain)\b",q))
        if parsed.intent=="identity":
            identity=profile["self"]["identity"]
            issues=profile["self"]["observed_issues"]
            label=", ".join(f"{k} {n}" for k,n in sorted(issues.items())) or "none recorded"
            add(40,f"{identity['name']}, {identity['role']}. Guiding rule: {identity['stance']}. "
                   f"{identity['boundary']} Reply checks in 30 days: {label}. No claim of live access.")
        if parsed.intent=="relationship":
            rel=profile["relationship"]
            add(34,f"Working relationship: {rel['level']}, {rel['successful_days']} days of reported success. "
                   "Do not infer intimacy, trust permissions or shared history with other assistants.")
        general=parsed.intent=="preference"
        patterns=profile["user"]["methods"]
        if patterns and (general or re.search(r"\b(teach me|help me learn|help me start)\b",q)):
            top=patterns[0]
            add(31,f"Tentative preference: {top['method']} helped across {top['topics']} topics "
                   f"on {top['days']} observation days. Recheck if the task differs.")
        if mode=="upbeat" and safe and "Omit teasing" not in style:
            add(13,"A recent explicit cue supports a little enthusiasm. Keep the facts steady.",kind="style")
        if mode=="settling":
            add(14,"Ease back to an ordinary pace. Keep the delivery restrained.",kind="style")

        notes=self.consolidate(now,rows)
        for k,variants in notes.items():
            if not matched(k,words) or len(groups.get(k,{}))>1: continue
            if len(variants)>1:
                if safe and (explicit or not self.db.execute("select 1 from held where topic=?",("note:"+self._key(k),)).fetchone()):
                    add(21,f"Which {k} observation still applies?","note:"+self._key(k))
                continue
            v=variants[0]
            extra=f" First {v['first']}, last {v['last']}, confidence {v['confidence']}." if curiosity else ""
            duration="1 day" if v["days"]==1 else f"{v['days']} days"
            label="Earlier user note" if v["at"]<=overtaken.get(k,0) else "User note"
            add(17,f"{label} about {k} ({v['tier']}, {duration}, provisional): {v['value']}.{extra}")
        for a,b in self.db.execute("select a,b from links where at<=? order by at desc",(now,)):
            a,b=self._show(a),self._show(b)
            target=b if matched(a,words) else a if matched(b,words) else None
            if not target or matched(target,words): continue
            group=groups.get(target,{})
            if len(group)==1:
                evidence=next(iter(group.values()))
                fact=max(evidence,key=lambda r:(r["confidence"],r["at"]))
                origins=", ".join(sorted({r["origin"] for r in evidence}))
                add(9,f"Linked by user to {target} · {origins}: {fact['value']}")
            elif not group and len(notes.get(target,()))==1 and notes[target][0]["tier"]=="durable":
                add(9,f"Linked by user to {target} · provisional note: {notes[target][0]['value']}")
        if curiosity:
            for k,variants in groups.items():
                if matched(k,words) and len(variants)==1:
                    evidence=next(iter(variants.values()))
                    src=", ".join(f"{r['origin']} on {iso(r['at'])}" for r in evidence)
                    add(22,f"Basis for {k}: {src}. Recorded confidence {max(r['confidence'] for r in evidence):.2f}.")
        outcomes=defaultdict(list)
        callbacks=defaultdict(list)
        for r in rows:
            if not matched(r["topic"],words): continue
            if r["kind"]=="outcome" and now-r["at"]<90*c.DAY: outcomes[r["topic"]].append(r)
            if r["kind"]=="joke" and now-r["at"]<60*c.DAY: callbacks[(r["topic"],r["detail"])].append(r)
        for k,evidence in outcomes.items():
            options=choose_method(evidence,now)
            best=options[0]
            mentioned=list(dict.fromkeys(METHODS[name] for name in METHOD_NAME.findall(q)))
            if parsed.intent=="comparison" and (mentioned or re.search(r"\b(?:methods|approaches|alternatives)\b",q)):
                available=[o["method"] for o in options]
                if len(mentioned)>=2:
                    first,other=mentioned[:2]
                else:
                    first=best["method"]
                    other=next((m for m in mentioned+available if m!=first),None)
                if other:
                    add(26,compare_trials(evidence,first,other))
                    if best["method"] not in (first,other): continue
            tied=len(options)>1 and best["score"]-options[1]["score"]<.04
            if tied or best["score"]<.67 or best["weight"]<1.6 or best["days"]<2:
                if parsed.leading:
                    for method in options:
                        if method["method"] in mentioned and method["failed"]>=2 and method["score"]<.5:
                            add(25,f"{method['method'].capitalize()} failed on {method['failed']} days for {k}. "
                                   "Explain disagreement when warranted. Evidence does not establish a winner.")
                            break
                continue
            recommendation=(f"Recommend {best['method']} for {k} based on {best['days']} distinct days "
                            f"(observed success score {best['score']:.2f}).")
            failed=next((m for m in options[1:] if m["failed"]>=2 and m["score"]<.5),None)
            if failed:
                recommendation+=f" {failed['method'].capitalize()} failed {failed['failed']} times. Offer the alternative as a trial."
            if len(options)>1:
                runner=options[1]
                latest={r["detail"]:iso(r["at"]) for r in evidence}
                recommendation+=(f" Recent results favor {best['method']} (last {latest[best['method']]}) "
                                 f"over {runner['method']} ({runner['score']:.2f}, last {latest[runner['method']]}).")
            if parsed.leading:
                recommendation+=" Explain disagreement when warranted. Change the conclusion only with new evidence."
            add(25,recommendation)
        if not safe: return
        for r in self.db.execute("select * from unresolved where at between ? and ? order by at desc",
                                 (now-30*c.DAY,now)):
            k=self._show(r["topic"])
            if self._hidden(r["at"],r["topic"],r["question"]): continue
            if matched(k,words) and (r["shown"] is None or explicit) and r["at"]>closed.get(k,0):
                add(11,f"Unfinished point about {k}. Ask once if useful: {r['question']}","open:"+r["topic"])
        if "dry humor" in style:
            for (k,phrase),entries in callbacks.items():
                if len({iso(r["at"]) for r in entries})<2: continue
                last=self.db.execute("select last_used from reactions where topic=?",(self._key(k),)).fetchone()
                if not last or last[0]<=now-14*c.DAY:
                    add(7,f"Optional callback for {k}, welcomed twice: {phrase}. Skip if forced.","joke:"+self._key(k))

    def mark_prompt(self,prompt,now):
        if prompt.startswith("open:"):
            self.db.execute("update unresolved set shown=? where topic=?",(now,prompt[5:]))
        elif prompt.startswith("joke:"):
            self.db.execute("insert or replace into reactions values(?,?)",(prompt[5:],now))
        else:
            self.db.execute("insert or ignore into held values(?,?)",(prompt,"offered" if ":" in prompt else "conflict"))

# Import after defining the mixin so this module can also be loaded independently.
from . import continuity as c
