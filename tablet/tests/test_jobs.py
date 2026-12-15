"""Phase 2b. Exercise the local subprocess contract and job timer without model access."""
import os
import sqlite3
import subprocess
import tempfile
from pathlib import Path
from unittest.mock import patch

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
    assert cmd[0] == "llama-completion"
    for flag, value in [("-m", str(model)), ("-t", "3"), ("--temp", "0.2"), ("-n", "120")]:
        assert cmd[cmd.index(flag) + 1] == value
    assert kwargs["timeout"] == 120 and kwargs["check"]
    path = Path(cmd[cmd.index("-f") + 1])
    assert path.stat().st_mode & 0o077 == 0
    text = path.read_text()
    assert rt.NOTE_PROMPT in text and "clear" in text
    assert "clear" not in cmd
    prompts.append(path)
    return subprocess.CompletedProcess(cmd, 0, "clear")


def button(action, **fields):
    return jobs.settings(dict(action=action, **fields), door="app_button")


steps = [{"tool": "check_myself"}]
pending = jobs.suggest("check", steps, "test")
assert pending["status"] == "pending"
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

with patch.object(subprocess, "run", fake_llama), \
        patch.object(registry, "call_tool_guarded", return_value={"ok": True, "data": "clear"}) as call:
    assert rt.tick() == []
    button("add", name="check", steps=steps)
    assert rt.tick()[0]["status"] == "done"
    assert rt.tick() == [] and call.call_count == 1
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
print("PASS job timer, approval transitions, local completion and recovery")
