"""Check-in evidence through the real reading, tool and backup entry points."""
import json
import os
import sqlite3
import tempfile
import time
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import _paths

_paths.add_code_to_path()
tmp = tempfile.TemporaryDirectory()
root = Path(tmp.name)
os.environ.update(HOME=tmp.name, RIVIA_HOME=tmp.name, RIVIA_DIR=tmp.name,
                  RIVIA_DOTDIR=tmp.name, RIVIA_DB=str(root / "auth.db"))

import baseline
import rivia_checkin_proof as proof
import rivia_gcal as gcal
import rivia_memory_app as memory_app
import rivia_reading as reading
import rivia_registry as registry
import rivia_speak as speak
import rivia_toggles as toggles
import rivia_trust_app as trust_app


lex_path = root / "vad.tsv"
lex_path.write_text("ugh\t-0.9\t0.6\t0.1\ngreat\t0.9\t0.2\t0.3\n", encoding="utf-8")
lex = baseline.Lexicon(lex_path)
reading.CALENDAR = lambda *_: []
tune = dict(reading.code_tune(), flash_on=0)
now = int(time.time())
path = root / proof.DB


def take(mid, text, at=now, **fields):
    return reading.take({"message_id": mid, "text": text, "sent_at": at * 1000, **fields},
                        now=at, tune=tune, lex=lex)


def saved_messages():
    with closing(sqlite3.connect(path)) as db:
        return db.execute("select message_id, at, text, matches from messages order by at").fetchall()


missing = registry.checkin_evidence()
assert missing["found"] is False and "no saved evidence" in missing["say"]
assert not path.exists()
private = {"message_id": "private", "text": "ugh, private chat", "private": True}
assert trust_app.reading_after(private, 200) is None
assert take("private", "ugh, private chat", private=True) is None
take("secret", "My password is a made-up value.", now - 7200)
take("card", "4111 1111 1111 1111", now - 7100)
take("voice", "A completed transcript.", now - 7000, channel="voice")
assert not path.exists()

sentence = "Ugh, ugh. The plan fell through."
take("kept", sentence)
saved = saved_messages()
assert len(saved) == 1 and saved[0][:3] == ("kept", now, sentence)
assert [hit["term"] for hit in json.loads(saved[0][3])] == ["ugh", "ugh"]
result = registry.checkin_evidence("valence")
assert result["found"] and result["usual"] is None and result["observed"] == -0.9
assert result["message_count"] == 1 and "word list" in result["note"]
message, = result["messages"]
assert message["at"] == now and message["time"] and message["sentence"] == sentence
assert message["value"] == -0.9 and message["words"] == [{"term": "ugh", "v": -0.9, "a": 0.6, "d": 0.1}] * 2
assert not registry.checkin_evidence("words")["found"]
with closing(sqlite3.connect(root / "body.db")) as db:
    assert sentence not in "\n".join(db.iterdump())
assert sentence not in json.dumps(speak.read_waiting(now=now + 1))
assert registry.checkin_evidence()["found"]
take("followup-question", "What? Ugh, like what?", now + 2)
assert speak.item_states("checkin")["day_off:valence:down:%d" % (now + 2)][0] == "waiting"
assert reading.checkin_evidence(now=now + 2)["messages"][0]["sentence"] == sentence
speak.drop_waiting(source="checkin")

backup_copy = root / (proof.DB + ".bak-example")
backup_copy.write_bytes(path.read_bytes())
assert any(proof.DB in line for line in gcal.NOT_BACKED_UP)
assert "checkin_proof" not in gcal._backup_names()
assert gcal._open_part_db("checkin_proof") is None
assert not any(proof.DB in label for label, *_ in gcal.bak_items())
assert not any(proof.DB in label for label, _ in gcal._files_under(str(root), "fixture/"))

assert not reading.checkin_evidence(now=now + proof.KEEP_S + 3)["found"]
assert saved_messages() == []
with closing(sqlite3.connect(path)) as db:
    assert db.execute("select count(*) from checkins").fetchone()[0] == 0

later = now + proof.KEEP_S + 60
take("edited", "The plan worked out well.", later - 120)
take("edited", "My password is a made-up value.", later - 119)
assert "edited" not in {row[0] for row in saved_messages()}
tune.update(run_size=1, min_messages=3)
for n in range(4):
    take("normal-%d" % n, "The plan worked out well.", later - 86400 + n)
take("long", "The plan for the afternoon worked out well for everyone on the team.", later)
length = reading.checkin_evidence("words", now=later)
assert length["found"] and length["observed"] == 13 and length["usual"] == 5
assert length["messages"][0]["value"] == 13 and length["messages"][0]["words"] == []

tune["keep_days"] = 1
take("prune", "The plan worked out well.", later + 2 * 86400)
assert "long" not in {message[0] for message in saved_messages()}
assert not reading.checkin_evidence("words", now=later + 2 * 86400)["found"]
toggle_at = later + 2 * 86400 + 1
toggles.set_switch("l7.8", False, door="app_button", now=toggle_at)
assert saved_messages() == []
assert take("ask-off", "ugh", toggle_at + 1) is not None and saved_messages() == []
toggles.set_switch("l7.8", True, door="app_button", now=toggle_at + 2)
tune.update(min_messages=1000, asks_per_day=100)
take("reenabled", "Ugh, ugh. The plan fell through.", toggle_at + 3)
assert {row[0] for row in saved_messages()} == {"reenabled"}
with patch.object(registry, "_gate_open", return_value=True), patch.object(reading.time, "time", return_value=toggle_at + 4):
    guarded = registry.call_tool_guarded("checkin_evidence", {})
    assert guarded["found"] and guarded["messages"][0]["sentence"] == sentence


def record(at, measure, usual, values):
    sid = reading._question_id(f"day_off:{measure}:down", at)
    summary = {"measure": measure, "usual": usual, "direction": "down", "observed": values[0][1]}
    with closing(sqlite3.connect(root / "body.db")) as db:
        measured = [(reading.message(db, mid, with_hash=True), value) for mid, value in values]
        proof.keep_checkin(db, sid, at, summary, measured)
    speak.enqueue("Can I ask about your writing?", "The reading changed.", "checkin", sid, now=at)
    return sid


sample_at = toggle_at + 60
lex_path.write_text("plan\t0.1\t0.3\t0.1\nfine\t0.2\t0.3\t0.1\ngreat\t0.9\t0.3\t0.1\nugh\t-0.9\t0.6\t0.1\n",
                    encoding="utf-8")
lex = baseline.Lexicon(lex_path)
with patch.object(reading, "judge"):
    take("lighter-words", "A plan for the day is great.", sample_at)
    take("voice-sample", "A voice transcript.", sample_at + 1, channel="voice")
    take("secret-sample", "My password is a made-up value.", sample_at + 2)
    take("other-words", "That idea worked out fine.", sample_at + 3)
    take("ask-proof", "What? Ugh, like what?", sample_at + 4)

first_told = record(sample_at + 5, "valence", 0.7, [
    ("lighter-words", 0.5), ("voice-sample", 0.0), ("secret-sample", 0.0), ("other-words", 0.2),
])
second_told = record(sample_at + 6, "valence", 0.7, [("other-words", 0.2)])
waiting = record(sample_at + 7, "terse", 0.1, [("ask-proof", 1)])
with closing(sqlite3.connect(root / "routines.db")) as db, db:
    db.executemany("update talk_queue set status='told', told_at=? where source_id=?",
                   [(sample_at + 12, first_told), (sample_at + 10, second_told)])

result = reading.checkin_evidence(now=sample_at + 13)
assert result["found"] and result["measure"] == "valence" and result["message_count"] == 4
typed, voice, secret, other = result["messages"]
assert [hit["term"] for hit in typed["words"]] == ["plan"]
assert [hit["term"] for hit in other["words"]] == ["fine"]
assert typed["sentence"] == "A plan for the day is great."
for message in (voice, secret):
    assert message["sentence"] is None and message["words"] == [] and message["wording"] == "not saved"
assert {"voice-sample", "secret-sample"}.isdisjoint(row[0] for row in saved_messages())
request = reading.checkin_evidence("terse", now=sample_at + 13)
assert request["found"] and request["messages"][0]["sentence"] is None
assert "like what" not in json.dumps(request).lower()
with patch.object(reading, "switched_off", side_effect=lambda sid: sid == first_told):
    assert reading.checkin_evidence(now=sample_at + 13)["message_count"] == 1
with closing(sqlite3.connect(path)) as db, db:
    db.execute("update checkins set expires=? where source_id=?", (sample_at + 12, first_told))
remaining = reading.checkin_evidence(now=sample_at + 13)
assert remaining["measure"] == "valence" and remaining["message_count"] == 1
assert speak.item_states("checkin")[waiting][0] == "waiting"

assert toggles.runs("l7.8") and saved_messages()
toggles.set_switch("l7", False, door="app_button", now=sample_at + 14)
assert saved_messages() == []
with closing(sqlite3.connect(path)) as db:
    assert db.execute("select count(*) from checkins").fetchone()[0] == 0
assert take("reading-off", "ugh", sample_at + 15) is None and saved_messages() == []

clause = registry.self_facts_tools_clause()
assert all(name in clause for name in ("check-in proof", "triggers", "follow-ups", "my_tools"))
assert memory_app._units(memory_app.self_facts()) < 3400
tablet = _paths.CODE
entries = registry.listed_entries()
for service in ("calendar", "gmail", "maps", "files"):
    manifest = json.loads((tablet / "connectors" / service / "manifest.json").read_text())
    entries += [registry._Description(tool["name"], tool["kind"], "", f"connector:{service}")
                for tool in manifest["tools"]]
with patch.object(registry, "listed_entries", return_value=entries):
    clause = registry.self_facts_tools_clause()
    assert all(name in clause for name in ("calendar", "gmail", "maps", "files", "check-in proof", "my_tools"))
    assert memory_app._units(memory_app.self_facts()) < 3400
summary = "a" * 907
with patch.object(registry, "listed_entries", return_value=[registry._Description("example", "reads", summary)]):
    clause = registry.self_facts_tools_clause()
    assert 950 < memory_app._units(clause) <= 960 and summary in clause
print("Check-in proof, expiry, privacy, switches, tool and backup exclusions passed")
