"""Phase 2b. Exercise the local subprocess contract and job timer without model access."""
import asyncio
import json
import os
import sqlite3
import subprocess
import tempfile
import threading
from pathlib import Path
from unittest.mock import Mock, patch

import _paths
_paths.add_code_to_path()

tmp = tempfile.TemporaryDirectory()
os.environ.update(HOME=tmp.name, RIVIA_HOME=tmp.name, RIVIA_DIR=tmp.name, RIVIA_DOTDIR=tmp.name)
import rivia_jobs as jobs
import rivia_routines as rt
import rivia_registry as registry

model = Path(tmp.name, "fake model.gguf")
model.touch()
os.environ["RIVIA_LOCAL_MODEL"] = str(model)
prompts = []


def fake_llama(cmd, **kwargs):
    assert cmd[:4] == ["nice", "-n", "10", "llama-completion"]
    for flag, value in [("-m", str(model)), ("-t", "3"), ("--temp", "0.2"), ("-n", "120")]:
        assert cmd[len(cmd) - 1 - cmd[::-1].index(flag) + 1] == value

    path = Path(cmd[cmd.index("-f") + 1])
    assert path.stat().st_mode & 0o077 == 0
    text = path.read_text()
    assert rt.NOTE_PROMPT in text and "clear" in text
    assert "clear" not in cmd
    prompts.append(path)
    assert text.startswith("<|im_start|>system") and "<|im_end|>\n<|im_start|>user" in text
    assert text.endswith("<|im_start|>assistant\n")
    proc = Mock(returncode=0)
    proc.communicate.side_effect = lambda timeout: ("clear" if timeout == 120 else "", None)
    return proc


def button(action, **fields):
    return jobs.settings(dict(action=action, **fields), door="app_button")


steps = [{"tool": "check_myself"}]
pending = jobs.suggest("check", steps, "test")
assert pending["status"] == "pending"
try:
    jobs.settings(dict(action="approve", id=pending["id"]), door="rivia")
except ValueError:
    pass
else:
    raise AssertionError("Rivia approved a goal suggestion")
assert jobs.screen()["pending"] == [dict(id=pending["id"], name="check", why="test", steps=["check_myself"])]
import rivia_connectors_app as routes
from unittest.mock import AsyncMock

screen = asyncio.run(routes.jobs_screen(Mock(method="GET")))
assert screen.status_code == 200 and json.loads(screen.body) == jobs.screen()
with patch.object(jobs, "settings", side_effect=sqlite3.OperationalError):
    error = asyncio.run(routes.jobs_settings(Mock(method="POST", body=AsyncMock(return_value=b"{}"))))
    assert error.status_code == 500 and json.loads(error.body)["code"] == "internal"
button("decline", id=pending["id"])
try:
    button("approve", id=pending["id"])
except ValueError:
    pass
else:
    raise AssertionError("declined suggestion was revived")

try:
    jobs.settings(dict(action="add", steps=steps, name="check"), door="app")
except ValueError:
    pass
else:
    raise AssertionError("wrong door")

with patch.object(subprocess, "Popen", fake_llama), \
        patch.object(registry, "call_tool_guarded", return_value={"ok": True, "data": "clear"}) as call:
    assert rt.tick() == []
    button("add", name="check", steps=steps)
    assert rt.tick()[0]["status"] == "done"
    assert rt.tick() == [] and call.call_count == 1
    assert not prompts
    now = rt._now()
    for flag in ("live_open", "app_open"):
        rt.set_presence(False, False, now=now, **{flag: True})
        rt.write_notes()
        assert not prompts and not rt.active(now + 121)
    rt.clear_presence()
    import rivia_store
    with sqlite3.connect(rivia_store.db_path("today")) as db:
        db.execute("create table if not exists events(kind text, at real)")
        db.execute("insert into events(kind,at) values('message',?)", (now,))
    rt.write_notes()
    assert not prompts
    with patch.object(rt, "NOW", return_value=now + 301):
        rt.write_notes()
    assert len(prompts) == 1 and not prompts[0].exists()
    assert rt.read_waiting_notes()[0]["text"] == "clear"

# A server restart must never silently replay an interrupted call.
job = button("add", name="check", steps=steps)
with sqlite3.connect(rt.db_path()) as db:
    db.execute("update jobs set status='running' where id=?", (job["id"],))
jobs.recover()
assert not rt.tick()
with sqlite3.connect(rt.db_path()) as db:
    assert db.execute("select status from jobs where id=?", (job["id"],)).fetchone() == ("stopped",)
import rivia_stress
body = Path(tmp.name, "other.db")
with patch.object(rivia_store, "db_path", return_value=str(body)):
    assert not jobs.assessment(now)["pause"] and not body.exists()
    with sqlite3.connect(body) as db:
        db.execute("create table dials(at,stress,confidence,pause)")
        db.execute("insert into dials values(?,1,1,1)", (now,))
    assert jobs.assessment(now)["pause"]
    assert not jobs.assessment(now + rivia_stress.MAX_HOLD_S + 1)["pause"]

import baseline
import rivia_dream as dream
import rivia_model_limits as ml
with patch.object(dream, "key", return_value="key"), patch.object(dream, "at_limit", return_value=False), \
        patch.object(ml, "current_table", return_value=({dream.MODEL: {"rpd": None}}, {})), \
        patch.object(jobs, "_reason", return_value=("clear", 10, 0.1)):
    for limit, value in [("model_calls", 1), ("cost_usd", 0.1)]:
        button("add", name="budget", steps=[{"reason": "check"}] * 2, limits={limit: value})
        assert jobs.tick()[0]["status"] == "stopped"
        with sqlite3.connect(rt.db_path()) as db:
            assert db.execute("select status from job_runs order by id desc").fetchone()[0] == "budget_" + limit
    job = button("add", name="rate", steps=[{"reason": "check"}] * 11, limits={"model_calls": 12})
    for _ in range(10):
        assert jobs.tick(now=now)[0]["status"] == "ready"
    with sqlite3.connect(rt.db_path()) as db:
        assert db.execute("select status from job_runs order by id desc").fetchone()[0] == "rate_guard"
        goal = json.loads(db.execute("select limits_json from jobs where id=?", (job["id"],)).fetchone()[0])
    button("stop", id=job["id"])
    with sqlite3.connect(rt.db_path()) as db:
        db.execute("delete from job_runs")
        for i in range(31):
            rid = db.execute("insert into job_runs(at,step,tool,status) values(?,0,'reason','running')",
                             (now,)).lastrowid
            assert jobs._reserve(db, rid, now) == (i < 30)
request = jobs._reason_body("compare", "outside", goal, True)
assert request["generation_config"]["thinking_level"] == "low"
assert "[END OUTSIDE TEXT]" in request["input"][0]["content"]
with patch.object(baseline, "HTTP", side_effect=[{"status": status, "id": "abc"}
        for status in ("queued", "pending", "in_progress", "completed")]) as http, \
        patch.object(jobs.time, "sleep"), patch.object(dream, "_record_usage"):
    jobs._reason(request, "key", 120)
    assert [call.args[0] for call in http.call_args_list] == ["POST", "GET", "GET", "GET"]

async def shutdown():
    started, killed = threading.Event(), threading.Event()
    proc = Mock(returncode=-9)
    proc.kill.side_effect = killed.set

    def wait(timeout):
        started.set()
        killed.wait(5)
        return "", None

    proc.communicate.side_effect = wait
    with patch.object(rt, "active", return_value=False), patch.object(subprocess, "Popen", return_value=proc):
        with sqlite3.connect(rt.db_path()) as db:
            rt.queue_note(db, "test", "clear", False, False)
        timer = asyncio.create_task(rt.loop())
        assert await asyncio.to_thread(started.wait, 3)
        timer.cancel()
        try:
            await timer
        except asyncio.CancelledError:
            pass
        assert killed.is_set()


asyncio.run(shutdown())
print("PASS job timer, approval transitions, local completion and recovery")
