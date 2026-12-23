"""Offline English intent ranking and constrained, attributed slot extraction.

Read intents use weighted concept similarity. Only high precision explicit patterns
can write. The vectorizer never learns from a private turn or stores raw inputs.
"""
from collections import Counter
from dataclasses import dataclass
from datetime import date
import math
import re
import unicodedata

PRIVATE = re.compile(r"^\s*/private(?=$|[^\w])",re.I)
def private(text):
    # Clipboard and IME format marks can appear before or inside the command.
    # Normalize only for recognition, never modify the message being stored.
    prefix=unicodedata.normalize("NFKC",text)
    if "/" not in prefix: return False
    if PRIVATE.match(prefix): return True
    return bool(PRIVATE.match("".join(ch for ch in prefix if unicodedata.category(ch) not in {"Cf","Mn","Me"})))

def normalize(text):
    return " ".join(unicodedata.normalize("NFKC",text).replace("’","'").replace("‘","'").split())

# Concepts can express several surface forms. Single-keyword queries cannot win
# just by matching a content-free word such as "I" or "know".
CONCEPTS = {
    "limits":"limits limitations boundaries constraints restrictions capabilities ability abilities permitted allowed permission permissions capable able",
    "us":"us we our relationship rapport familiarity familiar together",
    "each":"each other another",
    "learn":"learn learning study taught teaching learnings understand grasp",
    "works":"works worked effective helps helped best approach preferred preference preferences benefit suits",
    "self":"yourself yourself review reflect",
    "know":"know knew known understand",
    "history":"history past previously previous progress timeline",
    "why":"why source origin evidence basis explanation explain",
    "compare":"compare comparison comparing versus vs alternative alternatives instead better worse different against over",
    "me":"me my myself i",
    "you":"your yours you you're",
    "brief":"brief briefly concise succinct short quick shorter summary summarize summarise compressed condensed tldr",
    "detail":"detailed details detail depth thorough thoroughly comprehensive full expand elaborate",
}
LEX={word:concept for concept,words in CONCEPTS.items() for word in words.split()}
LEX.update({"understand":"learn","myself":"me","we're":"us"})
FUNCTION=set("a an the as to of and or do be in on with at for are is am was were would could can might should have has had did this that much how what which when where well please tell give about now there it usually really still".split())

def vector(text):
    words=[LEX.get(w,w) for w in re.findall("[a-z]+(?:'[a-z]+)?",text.lower()) if w not in FUNCTION]
    return set(words)

PROTOTYPES={
    "identity":["your limits","what can you do","who are you","about yourself","what can't you do",
                "what you are not allowed to do","your boundaries and role","your permission to act",
                "can you do that yourself","self review","how are you doing","what are your capabilities"],
    "relationship":["how well do you know me","how well do we know each other","our history",
                    "how familiar are we","how much do you know about me","our working relationship"],
    "preference":["how do I learn","what works for me","my learning style","how should I approach",
                  "how do I work","which teaching method suits me","how should you teach me","my preferences"],
    "comparison":["what if","compare alternatives","would this have worked better than that",
                  "how does it stack up against another","compare instead of","versus","which is more effective"],
}
EXAMPLES=[(label,vector(p)) for label,examples in PROTOTYPES.items() for p in examples]
DF=Counter(k for _,features in EXAMPLES for k in features)
WEIGHT={k:math.log(1+len(EXAMPLES)/(n+1)) for k,n in DF.items()}

def classify(q):
    """Weighted cosine in the prototype vocabulary, with explicit abstention."""
    features=vector(q)
    relevant=features & WEIGHT.keys()
    if not relevant: return ""
    scores={}
    norm=sum(WEIGHT[w]**2 for w in relevant)
    for label,example in EXAMPLES:
        common=example & relevant
        if not common or not (common-{"you","me","know","us","each","can","not"}): continue
        score=sum(WEIGHT[w]**2 for w in common)/math.sqrt(norm*sum(WEIGHT[w]**2 for w in example))
        scores[label]=max(scores.get(label,0),score)
    # Entity and subject guards disambiguate similar questions.
    if re.search(r"\b(?:my|our|his|her|their) (?:own )?(?:limits|limitations|boundaries|permissions|capabilities)\b",q):
        return ""
    if "limits" in features and re.search(
            r"\byour (?:own )?(?:limits?|limitations|capabilities|abilities|boundaries|permissions|constraints|restrictions)\b|"
            r"\b(?:you(?:'re| are)?|are you) (?:not )?(?:allowed|permitted|able) to do\b|"
            r"\bwhat are you (?:actually )?capable of\b",q):
        return "identity"
    if re.search(r"\b(?:know (?:about )?me|(?:we|us) (?:know|understand) (?:each other|one another)|"
                 r"our (?:working )?(?:relationship|rapport|familiarity)|how familiar are we|"
                 r"our (?:shared )?history(?! (?:on|with|of|for|about)\b))\b",q):
        return "relationship"
    if re.search(r"\b(what if|stack up against|compare|versus|vs|instead|alternative)\b",q): return "comparison"
    if re.search(r"\b(better|worse|effective)\b.*\b(than|or)\b",q): return "comparison"
    if re.search(r"\b(?:how are you doing|what can(?:'t)? you do|who are you)(?: now| today| yourself)?[?!. ]*$|"
                 r"\b(?:self review|about yourself)\b",q): return "identity"
    if re.search(r"\b(how do i work|how should i approach|learning style)\b",q): return "preference"
    if "me" not in features: scores.pop("preference",None)
    # A shared pronoun or a capability verb alone cannot establish the subject.
    scores.pop("identity",None)
    scores.pop("relationship",None)
    if not ("compare" in features): scores.pop("comparison",None)
    ranked=sorted(scores.items(),key=lambda p:-p[1])
    if not ranked or ranked[0][1]<.64 or len(ranked)>1 and ranked[0][1]-ranked[1][1]<.08: return ""
    return ranked[0][0]

MONTHS="january february march april may june july august september october november december".split()
MONTH={k:i for i,m in enumerate(MONTHS,1) for k in (m,m[:3])}
MONTH["sept"]=9
DATE=re.compile(r"\b(?:as of|back on|through|by|on|before|up to|until|as at)\s+"
                r"(?:(\d{4}-\d{1,2}-\d{1,2})|([a-z]+)\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4}))\b")
def history_day(q,today=None):
    m=DATE.search(q)
    if not m: return "" if "as of" in q else None
    try:
        if m[1]: y,mo,d=map(int,m[1].split("-"))
        else: y,mo,d=int(m[4]),MONTH[m[2]],int(m[3])
        day=date(y,mo,d)
        if not m[0].startswith(("as of ","as at ","back on ")):
            if day.isoformat()>(today or date.today().isoformat()): return None
            # Non-historical deadlines are ordinary conversation.
            if re.search(r"\b(?:deadline|due|let's|need to|plan to|will)\b",q) and not re.search(
                    r"\b(?:history|did|was|were|had|knew|previously)\b",q):
                return None
        if m[0].startswith("before "): day=date.fromordinal(day.toordinal()-1)
        return day.isoformat()
    except (KeyError,ValueError,OverflowError):
        return ""

def length(q):
    # Follow the last explicit direction, with negation scoped to its clause.
    request=""
    for clause in re.split(r"[,;.!?]|\b(?:but|instead)\b",QUOTES.sub(" ",q)):
        clause=clause.strip()
        short=re.search(r"\b(?:brief(?:ly)?|concise|succinct|summari[sz]e|few words|bottom line|"
                        r"straight to the point|tl;?dr|nutshell|one sentence|quick (?:answer|summary)|"
                        r"(?:keep|make) (?:it|this|that|(?:your |the )?(?:reply|answer)) short(?:er)?|"
                        r"short(?:er)? (?:answer|reply|summary|version))\b",clause) or clause in {"short","shorter"}
        long=re.search(r"\b(?:explain|walk me through|in depth|detail(?:s|ed)?|elaborate|"
                       r"thorough(?:ly)?|comprehensive|expand on)\b",clause)
        if not (short or long): continue
        negative=bool(re.search(r"\b(?:don't|do not|not|never|avoid|no)\b",clause))
        request="short" if bool(short)!=negative else "long"
    return request

# Discard reported speech before judging the speaker's feelings.
QUOTES=re.compile(r'"[^"]*"|“[^”]*”|(?<!\w)\x27[^\x27]*\x27(?!\w)|\x60[^\x60]*\x60')
CRISIS=re.compile(r"\b(emergency|accident|hospitali[sz]ed|intensive care|icu|funeral|died|passed away|"
                  r"death in (?:my|the|our) family|heart attack|had a stroke|lost (?:my|her|his) (?:dad|mom|mother|father|child)|"
                  r"life threatening|critical condition|bereavement|diagnosis|tragic|urgent|bad news|serious)\b")
SENSITIVE=re.compile(r"\b(grieving|grief|mourning|trauma|bereaved|heartbroken)\b")
RESET=re.compile(r"\b(?:i(?:'m| am) (?:feeling )?(?:okay now|ok now|fine now|better now|back to normal|"
                 r"no longer (?:overwhelmed|in a hurry|in a rush|rushed|frustrated|stressed))|"
                 r"i feel better now|i've calmed down)\b")
FIRST=re.compile(r"(?:^|[.!;,]\s*|\bbut\s+)(?:honestly[, ]+|right now[, ]+|actually[, ]+)?"
                 r"(?:i(?:'m| am| feel| feel like i'm| feel like i am| feel like| have been|'ve been) |"
                 r"i(?:'m| am) getting |feeling |(?=super |overwhelmed\b|swamped\b|burnt out\b))"
                 r"(?:(?:really|pretty|so|super|completely|very|quite|a bit|a little|still|currently|feeling|totally|extremely) )*"
                 r"(overwhelmed|overloaded|swamped|in a hurry|in a rush|rushed|excited|thrilled|"
                 r"frustrated|annoyed|stressed|upset|grieving|exhausted|burned out|burnt out)\b")
def affect(q):
    stripped=QUOTES.sub(" ",q)
    # Do not assign someone else's mood to the user. Sensitive topics can still
    # suppress optional humor without assigning a persistent emotion.
    sensitive=bool(SENSITIVE.search(stripped))
    context=re.sub(r"\b(?:not|isn't|no|never|nothing) (?:an? |really )?(urgent|emergency|serious)\b|"
                   r"\b(?:phone|battery|laptop|tablet|engine|computer) (?:just )?died\b","",stripped)
    # Exclude a disavowed report, while keeping real third-party losses serious.
    context=re.sub(r"\b(?:said|wrote|says|texted|told me)\b[^,;.!?]*\b(?:urgent|serious|emergency)\b"
                   r"[, ]+(?:not me|not us|not here)\b","",context)
    crisis=bool(CRISIS.search(context))
    stripped=re.sub(r"\b(?:said|wrote|texted|quoted|says|told me)\b[^.!;]*?(?=\bbut\b|[.!;]|$)","",stripped)
    if re.search(r"\b(?:if i|when i was|imagine|suppose|pretend|used to be)\b",stripped):
        return "",crisis,sensitive
    if RESET.search(stripped): return "reset",crisis,sensitive
    tone=""
    if re.search(r"\b(?:my (?:brain|mind|head) (?:is |feels )?(?:totally |completely |absolutely )?(?:fried|spinning|full|overloaded)|"
                 r"i can(?:not|'t) (?:take|process|absorb|handle) (?:all |any )?(?:of )?(?:this|that|it|more)|"
                 r"too much (?:information |to process )?at once|one (?:step|thing) at a time|slow down)\b",stripped) and not re.search(r"\b(?:not|never|don't|isn't)\b",stripped):
        tone="overwhelmed"
    frustration=re.sub(r"\b(?:isn't|not|never|wasn't) (?:really )?driving me\b","",stripped)
    if re.search(r"\b(?:driving me (?:crazy|nuts|up the wall)|i'm losing patience|i've had enough(?=[.!?,;]| of\b|$))\b",frustration):
        tone="frustrated"
    m=FIRST.search(stripped)
    if m:
        cue=m[1]
        if cue in ("thrilled","excited"): tone="excited"
        elif cue in ("overwhelmed","swamped","overloaded","exhausted","burned out","burnt out"): tone="overwhelmed"
        elif cue in ("in a rush","in a hurry","rushed"): tone="rushed"
        else: tone="frustrated"
    return tone,crisis,sensitive

TOPIC=r"[a-z][a-z0-9 _-]{0,47}"
EXPLICIT=re.compile(
    rf"(?:(?:remember for project|correction for|checkpoint for|routine for|"
    rf"(?:note|correct note|open question|joke) for) {TOPIC}: .+|"
    rf"(?:(?:forget|finish) (?:project|my)|forget note for|resolve) {TOPIC}[.!]?|"
    r"(?:remember that|actually,?) my (?:favorite colou?r|preferred units|preferred editor|favorite game|preferred voice) is [\w -]{1,62}[.!]?|"
    r"(?:no humor|allow humor|dry humor|shorter|more detail|reset style|please explain more|a little dry humor is fine)[.!]?)",re.I)
LINK=re.compile(rf"(?:link {TOPIC} to {TOPIC}|unlink {TOPIC} from {TOPIC})\.?",re.I)
OUTCOME=re.compile(rf"For {TOPIC}, ([\w -]{{1,36}}) (?:helped|failed)[.!]?",re.I)
def is_command(line,methods):
    if re.match(r"^(?:link|unlink|resolve) ",line,re.I):
        if CRISIS.search(line.lower()) or re.match(r"^(?:link|unlink) (?:between|to|from)\b",line,re.I):
            return False
    outcome=OUTCOME.fullmatch(line)
    return bool(EXPLICIT.fullmatch(line) or LINK.fullmatch(line) or
                (outcome and outcome[1].lower() in methods))
NEG=re.compile(r"\b(?:don't|do not|never|not to|won't|shouldn't|maybe|suppose|pretend|if|would|might|could have)\b")
def command(s,methods):
    """Extract typed slots. Leave guesses and indirect/quoted commands inert."""
    # Separate the request from the value. "Would you" is polite, while
    # "don't use varnish" after the project's colon is the detail to keep.
    direct=re.sub(r"^(?:(?:please|hey rivia)[, ]+|(?:can|could|would) you (?:please )?)","",s,flags=re.I)
    if re.match(r"^(?:can|could|would) you ",s,re.I) and direct.endswith("?"):
        direct=direct[:-1].rstrip()
    if re.search(r"\b(?:don't|do not|never) (?:save|remember|store|record|keep|log|memorize)\b",direct,re.I):
        return ""
    preference=re.fullmatch(
        r"(remember(?: that)?|save|actually,?|forget) my "
        r"(favou?rite colou?r|favou?rite game|preferred units|preferred editor|preferred voice)"
        r"(?: is ([\w -]{1,62}))?[.!]?",direct,re.I)
    if preference:
        verb,topic,value=preference.groups()
        if value and NEG.search(value.lower()): return ""
        topic=topic.lower().replace("favourite","favorite").replace("colour","color")
        if verb.lower()=="forget":
            # A conditional value cannot authorize deletion of the whole topic.
            return "Forget my "+topic if value is None else ""
        if value:
            prefix="Actually, my " if verb.lower().startswith("actually") else "Remember that my "
            return prefix+topic+" is "+value
    if EXPLICIT.fullmatch(s): return s
    if direct!=s and EXPLICIT.fullmatch(direct) and not NEG.search(direct.partition(":")[0].lower()):
        return direct
    plain=direct.rstrip(".! ")
    q=plain.lower()
    if re.fullmatch(r"i (?:don't|do not) want (?:any |any more |more )?(?:jokes?|humou?r|teasing)",q):
        return "No humor"
    if NEG.search(q) and not re.match(r"^(?:don't|do not) (?:joke|tease|use humor)",q): return s
    if re.fullmatch(r"(?:stop|avoid|no more|don't|do not|no) (?:jokes?|humou?r|joking|teasing|joke|tease|use humor)(?: around|,? (?:please|thanks)| from now on)?",q):
        return "No humor"
    if re.fullmatch(r"(?:you (?:can|may) (?:make )?|allow |resume |enable )(?:jokes?|joking|humou?r)(?: again| now)?",q):
        return "Allow humor"
    if re.fullmatch(r"(?:i (?:really |quite )?(?:enjoy|love|like|prefer|appreciate)|i'm into) (?:a little |some )?dry (?:wit|humou?r|jokes?)(?: sometimes| now and then)?",q):
        return "Dry humor"
    if re.fullmatch(r"(?:keep|make) (?:your )?(?:answers|replies|responses|it) (?:short|brief|concise|shorter)(?: please)?",q): return "Shorter"
    if re.fullmatch(r"(?:i prefer |give me )(?:more )?(?:detailed|thorough) (?:answers|responses|replies)",q): return "More detail"
    if "?" in q and not re.match(r"(?:connect|disconnect|associate|link|unlink|remember|keep in mind|i(?:'m| am)? (?:still )?(?:wondering|curious|wonder|need to know|haven't decided))\b",q):
        return s
    if re.match(r"^(?:link|unlink) (?:between|to|from)\b",q): return s
    m=(re.fullmatch(rf"(connect|associate|tie|relate|link) ({TOPIC}) (?:with|to|and) ({TOPIC})\??",q) or
       re.fullmatch(rf"(disconnect|separate|unlink) ({TOPIC}) from ({TOPIC})\??",q))
    if m:
        a,b=(v.removeprefix("the ") for v in (m[2],m[3]))
        return ("Unlink "+a+" from " if m[1] in ("unlink","disconnect","separate") else "Link "+a+" to ")+b
    # "Remember that ...?" can be a lookup. A direct "Would you
    # remember ...?" already had its polite request wrapper removed.
    if "?" in plain and re.match(r"^remember\b",q): return ""
    m=re.fullmatch(rf"(?:remember|make a note|note|keep in mind|jot down) (?:for|about) (?:the )?({TOPIC}) (?:that|[:\-]) (.+?)\??",plain,re.I)
    if m: return f"Note for {m[1]}: {m[2]}"
    m=re.fullmatch(rf"(?:remember|note|keep in mind|make a note) that (.+?) (?:for|on|about) (?:the )?({TOPIC})\??",plain,re.I)
    if m: return f"Note for {m[2]}: {m[1]}"
    # With a relation, keep the full claim. Dropping "fits" would turn a
    # statement about compatibility into a label without its meaning.
    m=re.fullmatch(rf"(?:remember|note|keep in mind|make a note) that ([^?]+? (?:fits|suits) (?:the )?({TOPIC}))",plain,re.I)
    if m: return f"Note for {m[2]}: {m[1]}"
    m=re.fullmatch(rf"(?:whenever|every time|when) i (?:start|begin|work on|get started on) ({TOPIC}?),? i (?:tend to|usually|normally|often|always|typically) (.+)",q)
    if m: return f"Routine for {m[1]}: {m[2]}"
    m=re.fullmatch(r"(?:i(?:'m| am) (?:still )?(?:wondering|curious(?: about)?)|i (?:still )?(?:wonder|need to know)|i haven't decided) ((?:what|how|which|when|where|whether|who)\b.+?)\??",plain,re.I)
    if m:
        question=m[1].rstrip(".?")
        target=re.search(r"(?:\b(?:for|about|on|to|with|the|our|my|this|fits|suits) )([a-z][\w-]*(?: [\w-]+){0,3})$",question,re.I)
        if target:
            topic=re.sub(r"^(?:our|the|my|this) ","",target[1],flags=re.I)
            return f"Open question for {topic}: {question[0].upper()+question[1:]}?"
    method=r"(?:(?:using |the |a |an ){0,2})([a-z -]{1,32}?)"
    liked=re.fullmatch(rf"i (?:really |quite |would )?(?:love|like|prefer|enjoy) {method} "
                       rf"(?:(?:when|while) (?:working )?on|for|with|on) (?:the )?({TOPIC})",q)
    if liked and liked[1] in methods:
        return f"For {liked[2]}, {methods[liked[1]]} helped."
    result=(r"(helped(?: me)?|worked(?: well| great| best)?|made sense|failed|didn't (?:help|work)(?: me)?|"
            r"(?:was|were|is|are) (?:very |really )?(?:useful|helpful|effective|unhelpful|ineffective))")
    m=re.fullmatch(rf"{method} (?:really |actually )?{result} (?:with|for|on|in) (?:the )?({TOPIC})",q)
    if m and m[1] in methods:
        outcome="failed" if re.search(r"\b(?:failed|didn't|unhelpful|ineffective)\b",m[2]) else "helped"
        return f"For {m[3]}, {methods[m[1]]} {outcome}."
    m=re.fullmatch(rf"(?:with|for|on) ({TOPIC}?),? (?:using )?([a-z -]{{1,32}}?) (helped(?: me)?|worked(?: well| great)?|failed|didn't work|didn't help)",q)
    if m and m[2] in methods:
        return f"For {m[1]}, {methods[m[2]]} "+("failed" if m[3].startswith(("failed","didn't")) else "helped")
    return s

@dataclass(frozen=True)
class Meaning:
    line:str
    command:bool
    intent:str
    day:object
    tone:str
    serious:bool
    sensitive:bool
    leading:bool

def interpret(text,methods,*,today=None):
    raw=text.strip()
    s=normalize(raw)
    q=s.lower()
    if len(s)>1200 or re.search(r"[\x00-\x1f\x7f\u2028\u2029\u202a-\u202e\u2066-\u2069]",raw):
        return Meaning(raw,False,"",None,"",False,False,False)
    line=command(s,methods)
    writing=is_command(line,methods)
    day=history_day(q,today) if not writing else None
    mood,urgent,sensitive=affect(q) if not writing else ("",False,False)
    leading=bool(re.search(r"\b(?:surely|agree|obviously|certainly|always|obvious|don't you think|wouldn't|isn't|must be|right\?)\b",q))
    return Meaning(line,writing,classify(q) if not writing else "",day,mood,urgent,sensitive,leading)
