"""Code jobs: plan first, Jordan approves that plan once, nothing runs without it (item 22).

Includes a small fake worker that follows coord/specs/w3-coding-worker.md with plain SQL, as the real one will."""
import hashlib
import json
import os
import re
import sqlite3
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import patch

tmp = tempfile.TemporaryDirectory()
os.environ.update(HOME=tmp.name, RIVIA_HOME=tmp.name, RIVIA_DIR=tmp.name, RIVIA_DOTDIR=tmp.name,
                  RIVIA_DB=os.path.join(tmp.name, "auth.db"),
                  RIVIA_ADMIN_TOKEN_PATH=os.path.join(tmp.name, "admin_token"),
                  RIVIA_GOOGLE_TOKEN_PATH=os.path.join(tmp.name, "google_token.json"),
                  RIVIA_JWT_KEY="agent-plan-test-only-signing-key")
os.environ.pop("RIVIA_CONNECTORS_DIR", None)
os.environ.pop("RIVIA_APPS_DIR", None)

import _paths
_paths.add_code_to_path()

from starlette.testclient import TestClient
import rivia_agent_jobs as jobs
import rivia_approval_feed as feed
import rivia_auth as auth
import rivia_routines as rt
import rivia_server
import rivia_taint as taint
import rivia_toggles as toggles

SETTINGS = "/phone/v1/settings/agent_jobs"
SCREEN = "/phone/v1/screens/agent_jobs"
PLAN = ("What I will change: add a small helper.\nFiles: skills/demo/helper.py, skills/demo/tests/test_helper.py\n"
        "Tests: one new test for the helper.\nCould go wrong: nothing outside the demo folder.")
PLAN_TWO = PLAN.replace("small helper", "tiny helper")
RISK = "rivia_agent_risk"
AUTO = SimpleNamespace(check_agent_job=lambda job: {"route": "auto", "why": ["fake: low risk"]})


def request(**over):
    args = dict(agent="codex", kind="code", goal="Add a helper to the demo skill.", targets=["skills/demo"],
                capabilities=[])
    if os.path.exists(rt.db_path()) and jobs._rows("select 1 from agent_jobs limit 1"):
        sql("update agent_jobs set created=created-200000")  # keeps order, stays under the five-a-day limit
    with patch.dict(sys.modules, {RISK: AUTO}):
        return jobs.request_agent_job(**(args | over))


def db_row(job_id):
    with closing(rt._open_ro()) as db:
        db.row_factory = sqlite3.Row
        return dict(db.execute("select * from agent_jobs where id=?", (job_id,)).fetchone())


def sql(query, args=()):
    with closing(rt._open_rw()) as db:
        return db.execute(query, args).rowcount


def refused(query, args=()):
    try:
        sql(query, args)
    except sqlite3.DatabaseError:
        return True
    return False


# ---------- the fake worker, written from the spec (plain SQL, no server module) ----------

def spec_hash(job_id, text):
    return hashlib.sha256(("job:%d\n%s" % (job_id, text)).encode()).hexdigest()


class FakeWorker:
    def __init__(self, name="fake-worker-1"):
        self.name = name
        self.prompts = []

    def plan_one(self, plan_text):
        with closing(rt._open_ro()) as db:
            row = db.execute("select id from agent_jobs where kind='code' and status='planning' "
                             "and plan_claimed_by is null order by created,id limit 1").fetchone()
        if not row:
            return None
        jid = row[0]
        if sql("update agent_jobs set plan_claimed_by=?,plan_started_at=?,plan_attempts=plan_attempts+1 "
               "where id=? and status='planning' and plan_claimed_by is null", (self.name, time.time(), jid)) != 1:
            return None
        if plan_text is None:
            sql("update agent_jobs set status='failed',finished_at=?,answer='no plan' where id=? and status='planning' "
                "and plan_claimed_by=?", (time.time(), jid, self.name))
            return jid
        sql("update agent_jobs set status='plan_ready',plan=?,plan_hash=?,plan_ready_at=?,plan_claimed_by=null "
            "where id=? and status='planning' and plan_claimed_by=?",
            (plan_text, spec_hash(jid, plan_text), time.time(), jid, self.name))
        return jid

    def build_one(self, changed, tests_ok=True):
        with closing(rt._open_ro()) as db:
            db.row_factory = sqlite3.Row
            rows = [dict(r) for r in db.execute("select * from agent_jobs where status='queued' and kind='code' "
                                                "order by created,id")]
        for job in rows:
            plan = job["approved_plan"]
            if not (plan and plan == job["plan"] and job["approved_door"] == "app_button"
                    and job["approved_hash"] == spec_hash(job["id"], plan)):
                continue  # never claim a code job without its approved plan
            if sql("update agent_jobs set status='running',claimed_by=?,started_at=? where id=? and status='queued'",
                   (self.name, time.time(), job["id"])) != 1:
                continue
            self.prompts.append("APPROVED PLAN (do exactly this):\n" + plan)
            folders = {p.rsplit("/", 1)[0] if "/" in p else "" for p in changed}
            allowed = {p.rsplit("/", 1)[0] for p in re.findall(r"[\w./-]+\.py", plan.split("Files:")[1].split("\n")[0])}
            if folders - allowed or not tests_ok:
                sql("update agent_jobs set status='failed',finished_at=?,answer=? where id=? and status='running' "
                    "and claimed_by=?", (time.time(), "outside the plan" if folders - allowed else "tests failed",
                                         job["id"], self.name))
            else:
                sql("update agent_jobs set status='done',finished_at=?,exit_code=0,answer='Tests: 3/3 passed',"
                    "pr_url='https://example.com/pr/1',usage_json=? where id=? and "
                    "status='running' and claimed_by=?",
                    (time.time(), json.dumps({"tests_passed": True}), job["id"], self.name))
            return job["id"]
        return None


def old_worker_picks():
    """The worker before this feature only ever looks at `queued`."""
    with closing(rt._open_ro()) as db:
        return db.execute("select id from agent_jobs where status='queued' and kind='code'").fetchall()


toggles.set_switch(jobs.SWITCH, True, door="app_button")

# 1. A code job is requested: planning, never auto, never queued, whatever the risk check says.
first = request()
assert first["ok"] and first["status"] == "planning" and first["route"] == "jordan", first
assert db_row(first["id"])["status"] == "planning" and db_row(first["id"])["plan"] is None
assert old_worker_picks() == []
assert not jobs.claim(first["id"], "w")
note = next(j for j in jobs.screen()["jobs"] if j["id"] == first["id"])
assert note["status_note"].startswith("I'm waiting to start the plan") and not note["plan_started"]
assert "codex" not in note["status_note"].lower()
assert [j for j in jobs.my_agent_jobs() if j["id"] == first["id"]][0]["note"] == note["status_note"]

# 2. The database refuses every way to queue or run it without an approved plan.
assert refused("update agent_jobs set status='queued' where id=?", (first["id"],))
assert refused("update agent_jobs set status='running' where id=?", (first["id"],))
assert refused("update agent_jobs set status='done' where id=?", (first["id"],))
assert refused("update agent_jobs set status='queued',approved_plan='x',plan='x',approved_hash='h' where id=?",
               (first["id"],))  # no app_button door
assert refused("insert into agent_jobs(created,by,agent,kind,goal,targets_json,capabilities_json,status) "
               "values(1,'rivia','codex','code','g','[]','[]','queued')")
assert db_row(first["id"])["status"] == "planning"

# 3. Raw email never goes to a code job.
mail = "From: a@example.com\nSubject: hello\nPlease fix this."
assert request(goal=mail)["code"] == "bad_job"
assert request(capabilities=["gmail.read"])["code"] == "bad_job"
assert request(goal="Forward -----Original Message----- stuff")["code"] == "bad_job"
assert request(kind="read", goal=mail)["ok"]  # only code jobs are limited here

# 4. Planning: one worker claims it; bad plans are refused; the plan arrives once.
with ThreadPoolExecutor(max_workers=2) as pool:
    assert sorted(pool.map(lambda w: jobs.plan_claim(first["id"], w), ("w1", "w2"))) == [False, True]
claimer = db_row(first["id"])["plan_claimed_by"]
other = "w1" if claimer == "w2" else "w2"
assert jobs.plan_submit(first["id"], claimer, "")["code"] == "bad_plan"
assert jobs.plan_submit(first["id"], claimer, "x" * 1501)["code"] == "bad_plan"
assert jobs.plan_submit(first["id"], claimer, "Just do it.")["code"] == "bad_plan"  # no Files list
assert jobs.plan_submit(first["id"], claimer, "Files: a/b.py")["code"] == "bad_plan"  # no test file
assert jobs.plan_submit(first["id"], claimer, "Files: a/b.py, a/test_b.py\nFrom: x@y.z\nSubject: hi")["code"] == "bad_plan"
assert jobs.plan_submit(first["id"], other, PLAN)["code"] == "not_yours"
assert jobs.plan_submit(first["id"], claimer, PLAN)["ok"]
assert jobs.plan_submit(first["id"], claimer, PLAN_TWO)["code"] == "not_yours"  # once only
stored = db_row(first["id"])
assert stored["status"] == "plan_ready" and stored["plan"] == PLAN and stored["plan_hash"] == jobs.plan_hash(first["id"], PLAN)
assert stored["plan_hash"] == spec_hash(first["id"], PLAN)
assert old_worker_picks() == [] and refused("update agent_jobs set status='queued' where id=?", (first["id"],))

# 5. Approvals shows it with the plan and its hash.
waiting = [j for j in feed.screen()["agent_jobs"] if j["id"] == first["id"]][0]
assert waiting["plan"] == PLAN and waiting["plan_hash"] == stored["plan_hash"] and waiting["can_edit_goal"]
assert feed.waiting_count() >= 1

# 6. Approval: app_button only, this job, this plan text, once.
good = dict(id=first["id"], action="approve", plan_hash=stored["plan_hash"])
for bad_door in ("admin", "rivia", "chat"):
    try:
        jobs.settings(good, door=bad_door)
        raise AssertionError("wrong door accepted")
    except ValueError:
        pass
for body in (dict(id=first["id"], action="approve"),
             dict(good, plan_hash="0" * 64),
             dict(good, plan_hash=spec_hash(first["id"] + 1, PLAN)),
             dict(good, plan_hash=5)):
    try:
        jobs.settings(body, door="app_button")
        raise AssertionError("approval without the exact plan accepted: %r" % body)
    except ValueError:
        pass
assert db_row(first["id"])["status"] == "plan_ready"
toggles.set_switch(jobs.SWITCH, False, door="app_button")
try:
    jobs.settings(good, door="app_button")
    raise AssertionError("approved while off")
except ValueError:
    pass
assert not jobs.plan_claim(first["id"], "w3")
toggles.set_switch(jobs.SWITCH, True, door="app_button")

# 7. Editing the goal once sends it back to planning, wipes the plan, and the old approval no longer works.
edit = dict(id=first["id"], action="edit_goal", goal="Add a helper to the demo skill, with a docstring.")
assert jobs.settings(edit, door="app_button")["status"] == "planning"
after_edit = db_row(first["id"])
assert after_edit["plan"] is None and after_edit["plan_hash"] is None and after_edit["goal_edits"] == 1
assert after_edit["goal"] == edit["goal"]
try:
    jobs.settings(good, door="app_button")
    raise AssertionError("old approval accepted after an edit")
except ValueError:
    pass
assert jobs.plan_claim(first["id"], "w1") and jobs.plan_submit(first["id"], "w1", PLAN_TWO)["ok"]
new_hash = db_row(first["id"])["plan_hash"]
assert new_hash != good["plan_hash"]
try:
    jobs.settings(good, door="app_button")  # the plan Jordan saw earlier
    raise AssertionError("approved a plan he had not seen")
except ValueError:
    pass
for body in (edit, dict(edit, goal=mail)):
    try:
        jobs.settings(body, door="app_button")
        raise AssertionError("second or unsafe edit accepted")
    except ValueError:
        pass
assert not [j for j in feed.screen()["agent_jobs"] if j["id"] == first["id"]][0]["can_edit_goal"]

# 8. Approve: queued, plan stored word for word, once.
done = jobs.settings(dict(id=first["id"], action="approve", plan_hash=new_hash), door="app_button")
assert done == {"ok": True, "id": first["id"], "status": "queued"}
approved = db_row(first["id"])
assert approved["approved_plan"] == PLAN_TWO == approved["plan"] and approved["approved_door"] == "app_button"
assert approved["approved_hash"] == new_hash and approved["approved_at"]
try:
    jobs.settings(dict(id=first["id"], action="approve", plan_hash=new_hash), door="app_button")
    raise AssertionError("second approval accepted")
except ValueError:
    pass
# nothing about the plan or goal can change any more
for query in ("update agent_jobs set plan='other' where id=?", "update agent_jobs set approved_plan='other' where id=?",
              "update agent_jobs set goal='other' where id=?", "update agent_jobs set approved_hash='z' where id=?"):
    assert refused(query, (first["id"],)), query

# 9. The fake worker builds it: plan handed on word for word, folder rule, test proof.
worker = FakeWorker()
assert worker.build_one(["skills/demo/helper.py", "skills/demo/tests/test_helper.py"]) == first["id"]
assert worker.prompts == ["APPROVED PLAN (do exactly this):\n" + PLAN_TWO]
final = db_row(first["id"])
assert final["status"] == "done" and final["pr_url"] and final["claimed_by"] == "fake-worker-1"

second = request(goal="Another helper.")
assert FakeWorker().plan_one(PLAN) == second["id"]
jobs.settings(dict(id=second["id"], action="approve", plan_hash=db_row(second["id"])["plan_hash"]), door="app_button")
assert FakeWorker().build_one(["tablet/core/rivia_agent_jobs.py"]) == second["id"]  # a file outside the plan's folders
assert db_row(second["id"])["status"] == "failed" and db_row(second["id"])["answer"] == "outside the plan"
assert jobs.outside_plan(PLAN, ["skills/demo/helper.py", "tablet/x.py", "skills/demo/tests/a.py", "skills/other/b.py"]) == [
    "tablet/x.py", "skills/other/b.py"]
assert jobs.plan_folders(PLAN) == {"skills/demo", "skills/demo/tests"}

third = request(goal="Third helper.")
FakeWorker().plan_one(PLAN)
jobs.settings(dict(id=third["id"], action="approve", plan_hash=db_row(third["id"])["plan_hash"]), door="app_button")
assert FakeWorker().build_one(["skills/demo/helper.py"], tests_ok=False) == third["id"]
assert db_row(third["id"])["status"] == "failed" and db_row(third["id"])["answer"] == "tests failed"
# done without a PR or a passing run is refused by the database, and the server's own claim needs the plan too
fourth = request(goal="Fourth helper.")
FakeWorker().plan_one(PLAN)
jobs.settings(dict(id=fourth["id"], action="approve", plan_hash=db_row(fourth["id"])["plan_hash"]), door="app_button")
assert jobs.claim(fourth["id"], "srv", now=100)
assert refused("update agent_jobs set status='done',pr_url='https://x/1' where id=?", (fourth["id"],))
assert refused("update agent_jobs set status='done',usage_json='{\"tests_passed\": false}',pr_url='https://x/1' "
               "where id=?", (fourth["id"],))
assert refused("update agent_jobs set status='done',usage_json='{\"tests_passed\": true}' where id=?", (fourth["id"],))
assert sql("update agent_jobs set status='done',usage_json='{\"tests_passed\": true}',pr_url='https://x/1' "
           "where id=?", (fourth["id"],)) == 1

# 10. Decline from plan_ready; decline while planning.
fifth, sixth = request(goal="Fifth."), request(goal="Sixth.")
FakeWorker().plan_one(PLAN)  # claims the oldest planning job: fifth
assert jobs.settings(dict(id=fifth["id"], action="decline"), door="app_button")["status"] == "declined"
assert jobs.settings(dict(id=sixth["id"], action="decline"), door="app_button")["status"] == "declined"
assert old_worker_picks() == []

# 11. Crash while planning: the claim is released once, then the job fails; running jobs still fail on time.
seventh = request(goal="Seventh.")
t0 = 1_000_000.0
assert jobs.plan_claim(seventh["id"], "crashy", now=t0)
assert jobs.sweep(now=t0 + 600) == 0 and db_row(seventh["id"])["plan_claimed_by"] == "crashy"
jobs.sweep(now=t0 + 721)
assert db_row(seventh["id"])["status"] == "planning" and db_row(seventh["id"])["plan_claimed_by"] is None
assert jobs.plan_claim(seventh["id"], "crashy", now=t0 + 800)
jobs.sweep(now=t0 + 800 + 721)
assert db_row(seventh["id"])["status"] == "failed" and db_row(seventh["id"])["answer"] == "The plan was not finished."
eighth = request(goal="Eighth.")
assert jobs.plan_claim(eighth["id"], "w", now=1) and jobs.plan_fail(eighth["id"], "w", "no plan came back")
assert db_row(eighth["id"])["status"] == "failed" and not jobs.plan_fail(eighth["id"], "w", "again")

# 12. Rivia tells him in her own words, once per event, no agent names.
with closing(rt._open_ro()) as db:
    told = db.execute("select topic,why,source_id from talk_queue order by id").fetchall()
topics = [t[0] for t in told]
assert any("plan" in t and t.startswith("I ") for t in topics), topics
assert any("built and tested" in t for t in topics) and any("couldn't finish" in t for t in topics), topics
assert all(not re.search(r"codex|claude|antigravity|agent|worker", t[0] + t[1], re.I) for t in told), told
before = len(told)
jobs.announce()
jobs.sweep()
with closing(rt._open_ro()) as db:
    assert db.execute("select count(*) from talk_queue").fetchone()[0] == before
assert len({t[2] for t in told}) == len(told)

# 13. Old rows: a code job queued or waiting before plans existed goes back to planning on upgrade.
with closing(rt._open_rw()) as db:
    db.execute("drop trigger agent_code_plan_status")
    db.execute("drop trigger agent_code_plan_insert")
    db.execute("insert into agent_jobs(created,by,agent,kind,goal,targets_json,capabilities_json,status) "
               "values(1,'rivia','codex','code','old','[]','[]','queued')")
    legacy = db.execute("select max(id) from agent_jobs").fetchone()[0]
jobs._SCHEMA_DONE.clear()
jobs._ensure_schema()
assert db_row(legacy)["status"] == "planning"
assert refused("update agent_jobs set status='queued' where id=?", (legacy,))

# 14. Over HTTP: the app token reaches it; the plan hash rides along.
jobs.settings(dict(id=legacy, action="decline"), door="app_button")
ninth = request(goal="Ninth.")
FakeWorker().plan_one(PLAN)
routes = [r for r in rivia_server.phone_routes() if r.path in (SETTINGS, SCREEN)]
with TestClient(auth.build_app(extra_routes=routes)) as client:
    headers = {"Authorization": "Bearer " + auth.mint_door_token("app")["token"]}
    shown = [j for j in client.get(SCREEN, headers=headers).json()["jobs"] if j["id"] == ninth["id"]][0]
    assert shown["plan"] == PLAN and shown["status"] == "plan_ready" and shown["can_edit_goal"]
    assert client.post(SETTINGS, headers=headers, json=dict(id=ninth["id"], action="approve")).status_code == 400
    assert client.post(SETTINGS, json=dict(id=ninth["id"], action="approve", plan_hash=shown["plan_hash"])).status_code == 401
    ok = client.post(SETTINGS, headers=headers, json=dict(id=ninth["id"], action="approve", plan_hash=shown["plan_hash"]))
    assert ok.status_code == 200 and ok.json()["status"] == "queued"
    assert client.post(SETTINGS, headers=headers,
                       json=dict(id=ninth["id"], action="approve", plan_hash=shown["plan_hash"])).status_code == 400

# 15. Nothing in this module can change her mood, and nothing merges.
src = open(jobs.__file__).read()
assert "rivia_emotion" not in src and "mood" not in src and "subprocess" not in src and "gh pr" not in src
taint.clear()
print("agent plan checks passed")
