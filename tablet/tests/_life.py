"""A made-up tablet for tests that follow Rivia's memory from start to end (T243).

A Life is one throwaway folder. Every sit() is a new server process on it, so the tablet restarts in between, and every step
goes through the phone's own routes. The clock can be set to a made-up day. Nothing real is reached: the key is made up, the
calendar is empty, and every model call lands in the fake model below, which reads the real request it is sent."""
import json
import os
import secrets
import subprocess
import sys
import tempfile

SITTING = r'''
import asyncio, datetime as dt, json, os, re, socket, sys, threading, time, urllib.error, urllib.request
REAL, SHIFT = time.time, [0.0]
time.time = lambda: REAL() + SHIFT[0]
class Clock(dt.datetime):                          # datetime.now follows the made-up clock too
    @classmethod
    def now(cls, tz=None):
        return cls.fromtimestamp(time.time(), tz)
dt.datetime = Clock
import _paths
_paths.add_code_to_path()
import uvicorn
from fastmcp import Client
import baseline, rivia_auth as ra, rivia_connectors as connectors, rivia_dream as dream, rivia_import as imp, rivia_line_wait as lw
import rivia_followups as followups, rivia_memory as memory, rivia_projects as projects, rivia_reading as rd
import rivia_reading_flash as flash, rivia_server as rs, rivia_speak as speak, rivia_tools as tools

MODEL, SEEN = json.loads(sys.argv[2]), []

def reader(kind, text):
    """The fake model. It knows made-up rules (the test's), and answers only from lines that are in the request."""
    log = {int(i): line for i, line in re.findall(r"^\[(\d+)\] (.*)$", text, re.M)}
    mems = {int(i): line for i, line in re.findall(r"^\[m(\d+)\] (.*)$", text, re.M)}
    if kind == "night":
        out = {k: [] for k in dream.LISTS + ("reply_grades", "tool_grades")}
        for rule in MODEL.get("night", []):
            ids = [i for i, line in log.items() if rule["line"] in line]
            known = [i for i, line in mems.items() if rule.get("memory", "\0") in line]
            if not ids or (rule["do"] != "new" and not known):
                continue
            item = {k: rule[k] for k in ("text", "kind", "about", "happened", "reason") if k in rule}
            item.update(source_event_ids=ids, confidence=0.9)
            if rule["do"] == "forgets":
                item = {"reason": "He asked.", "source_event_ids": ids}
            if known:
                item["memory_id"] = known[0]
            out[rule["do"]].append(item)
        return dict(out, report=["Sorted the day."], how_she_did=[])
    if kind == "projects":                         # every topic with enough memories and no project becomes one
        about, taken = {}, {k.strip() for ks in re.findall(r"keys=\[(.*?)\]", text) for k in ks.split(",")}
        for i, line in mems.items():
            about.setdefault(re.match(r"about='(.*?)'", line).group(1), []).append(i)
        return {"attach": [], "summaries": [], "seen": [],
                "start": [dict(MODEL["projects"][k], keys=[k], memory_ids=ids) for k, ids in about.items()
                          if k in MODEL.get("projects", {}) and k not in taken and len(ids) >= 3]}
    return {"memories": [{k: r[k] for k in ("text", "kind", "about")} for r in MODEL.get("import", []) if r["line"] in text],
            "dropped_instructions": 0, "dropped_secrets": 0}

def model(method, url, body, api_key, timeout=None):
    asked = (body or {}).get("system_instruction")
    kind = {dream.INSTRUCTION: "night", projects.INSTRUCTION: "projects", imp.INSTRUCTION: "import"}.get(asked)
    if "tone" in MODEL and asked in (flash.RATER, flash.RATER_PLAIN):      # the quick read of one message
        said = body["input"][0]["content"]
        valence = next((v for word, v in MODEL["tone"].items() if word in said), 0)
        tone = dict(valence=valence, arousal=0, dominance=0, other_reading=False)
        return {"status": "completed", "outputs": [{"type": "text", "text": json.dumps(tone)}], "usage": {}}
    if kind is None or MODEL.get("down"):
        raise OSError("no network in tests")
    text = body["input"][0]["content"]
    SEEN.append([kind, text])
    return {"status": "completed", "steps": [{"type": "model_output", "content": [
        {"type": "text", "text": json.dumps(reader(kind, text))}]}], "usage": {}}

baseline.HTTP, baseline.PACER, rd.CALENDAR = model, baseline.Pacer(0), lambda a, b: []
APP = [None]

def clock(day=None):
    if day:
        SHIFT[0] = dt.datetime.strptime(day, "%Y-%m-%d %H:%M").replace(tzinfo=memory.TZ).timestamp() - REAL()
    APP[0] = ra.mint_door_token("app", 1)["token"]

clock(MODEL.get("clock"))
tools.reset_install()
with socket.socket() as s:
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
server = uvicorn.Server(uvicorn.Config(rs.public_app(), host="127.0.0.1", port=port, log_level="error"))
threading.Thread(target=server.run, daemon=True).start()
while not server.started:
    time.sleep(0.02)

def http(path, body=None):
    q = urllib.request.Request("http://127.0.0.1:%d/phone/v1/%s" % (port, path),
                               data=None if body is None else json.dumps(body).encode())
    q.add_header("authorization", "Bearer " + APP[0])
    q.add_header("content-type", "application/json")
    try:
        with urllib.request.urlopen(q, timeout=20) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise SystemExit("%s: %d %s" % (path, e.code, e.read().decode()))

def words(chat, text, read=False, **extra):
    mid = extra.pop("mid", None) or "h%d" % time.time_ns()
    body = {"message_id": mid, "text": text, "sent_at": int(time.time() * 1000), **extra}
    if chat:
        body["chat_id"] = chat
    http("turn/words", body)
    while read and not lw.is_done(mid):            # read=True: her quick read of it is really over
        time.sleep(0.01)
    lw.mark_done(mid)
    return mid

def tool(name, args):
    async def call():
        async with Client("http://127.0.0.1:%d/rivia/v1/mcp" % port, auth=APP[0]) as c:
            return (await c.call_tool(name, args, raise_on_error=False)).structured_content
    return asyncio.run(call())

def she(chat, text):
    body = {"message_id": "r%d" % time.time_ns(), "text": text, "at": int(time.time() * 1000), "tool_only": False}
    if chat:
        body["chat_id"] = chat
    return http("turn/reply", body)["ok"]

out = []
for step, *a in json.loads(sys.argv[1]):
    time.sleep(0.004)
    if step == "switch":
        out.append(http("settings/toggles", {"id": a[0], "on": a[1]})["ok"])
    elif step == "clock":
        out.append(clock(a[0]))
    elif step == "he":                 # he writes in a chat; what her context for that reply says
        mid = words(*a[:2], **(a[2] if len(a) > 2 else {}))
        out.append(http("turn/context?mem_max=%s&after=%s" % (8000, mid))["memory"]["text"])
    elif step == "turn":               # the same, with everything her context holds
        mid = words(*a[:2], **(a[2] if len(a) > 2 else {}))
        out.append(http("turn/context?mem_max=%s&after=%s" % (8000, mid)))
    elif step == "at4000":             # the same, on a phone with the old limit
        out.append(http("turn/context?after=" + words(*a))["memory"]["text"])
    elif step == "phone":              # what the phone says about itself: headphones, app open...
        out.append(http("turn/presence", dict(dict(live=False, audio_on=False, headphones=True), **a[0]))["ok"])
    elif step == "tool":               # one of her own tools, through her own door
        out.append(tool(a[0], a[1] if len(a) > 1 else {}))
    elif step == "minute":             # the follow-ups' part of the per-minute timer, at the clock's time
        out.append([f["topic"] for f in followups.tick()])
    elif step == "queue":              # a line some part of her wants to tell him: topic, why, source, source id
        out.append(speak.enqueue(*a))
    elif step == "she":                # her finished reply
        out.append(she(*a))
    elif step == "private":
        words(None, a[0], private=True)
        out.append(http("turn/context?private=1&mem_max=8000"))
    elif step == "email":              # her real Gmail tool's run, with a made-up email: (who it's from, what it says)
        runner = dict(connectors._TOOL_RUNNERS["gmail_read_email"], needs_scopes=None, fn=lambda: {
            "ok": True, "text": a[1], "log": {"note": "Read an email from " + a[0]}})
        out.append(connectors._run_tool_body(runner, (), {}, fallback_note=None, now=None)[0]["ok"])
    elif step == "night":              # the nightly run's own timer, at the clock's time
        out.append([dream.tick(), dream.last_report()["lines"]])
    elif step == "model":
        out.append(MODEL.update(down=a[0] == "down"))
    elif step == "asked the model":    # every request so far: [kind, text]
        out.append(list(SEEN))
    elif step == "memory":
        con = memory.memory_open()
        con.execute("insert into memories(kind, text, about, confidence, created_at, updated_at) values (?,?,?,0.9,1,1)", a)
        con.close()
        out.append(True)
    elif step == "question":
        con = memory.memory_open()
        con.execute("insert into questions(text, why, priority, created_at, expires_at) values (?,'',1,1,?)",
                    (a[0], time.time() + 9e5))
        con.close()
        out.append(True)
    elif step == "project":
        out.append(bool(projects.add_project(a[0], summary=a[1])))
    elif step == "day log":            # what the nightly run will read
        con = memory.today_open()
        out.append([list(r) for r in con.execute("select kind, text, meta from events order by at, id")])
        con.close()
    elif step == "screen":
        out.append([m["text"] for m in http("screens/memory/items")["memories"]])
    elif step == "page":               # a page of the app: "memory/items", "projects" or "import"
        out.append(http("screens/" + a[0]))
    elif step == "tap":                # a tap on one: "memory/item", "projects" or "import"
        out.append(http("settings/" + a[0], a[1]))
    else:
        raise SystemExit("no such step: " + step)
server.should_exit = True
print("OUT " + json.dumps(out))
'''


class Life:
    def __init__(self, adaptive, **model):
        """model: the fake model's rules ("night", "projects", "import"), "tone" (its quick read of a message: how pleasant a
        word makes it, -3 to 3), "down", and "clock" (New York time)."""
        self.tmp, self.model = tempfile.TemporaryDirectory(prefix="rivia-life-"), model      # gone when the test ends
        self.dir = self.tmp.name
        self.env = dict(os.environ, HOME=self.dir, RIVIA_DIR=self.dir, RIVIA_HOME=self.dir,
                        RIVIA_DOTDIR=os.path.join(self.dir, "dot"), RIVIA_DB=os.path.join(self.dir, "auth.db"),
                        RIVIA_ADMIN_TOKEN_PATH=os.path.join(self.dir, "dot", "admin"), RIVIA_JWT_KEY=secrets.token_hex(32),
                        RIVIA_GOOGLE_TOKEN_PATH=os.path.join(self.dir, "dot", "g.json"), RIVIA_SIGNIN_CHECK="0",
                        RIVIA_NRC_LEXICON=os.path.join(self.dir, "none"), RIVIA_BODY_COLLECTOR="0", RIVIA_DREAM="0",
                        RIVIA_ROUTINES="0", RIVIA_DRIFT_WEEKLY="0", RIVIA_TRUST_KILL="0", RIVIA_MEMORY_LOG="1")
        self.env.pop("GEMINI_API_KEY", None)
        if model:
            self.env.update(GEMINI_API_KEY="made-up", RIVIA_DREAM="1")
        os.makedirs(self.env["RIVIA_DOTDIR"], mode=0o700)
        self.first = [["switch", "l9", True], ["switch", "l9.adaptive", adaptive]]

    def sit(self, *steps, clock=None):
        """One server process: do these steps, then stop it. Returns each step's outcome."""
        n, steps, self.first = len(self.first), [*self.first, *steps], []
        r = subprocess.run([sys.executable, "-c", SITTING, json.dumps(steps), json.dumps(dict(self.model, clock=clock))],
                           capture_output=True, text=True, cwd=os.path.dirname(os.path.abspath(__file__)), env=self.env,
                           timeout=300)
        out = [ln for ln in r.stdout.splitlines() if ln.startswith("OUT ")]
        assert r.returncode == 0 and out, (r.stdout[-500:], r.stderr[-2500:])
        return json.loads(out[0][4:])[n:]
