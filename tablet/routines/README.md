# routines/: generic timed routines for Rivia (Builder R1)

A routine is a read-only tool or a skillbook skill that runs on a New York time timer.
This folder ships with no routines; test routines live in temporary folders created by `tests/test_routines.py`.

## File format

Each routine lives in `tablet/routines/<name>/` (or `$RIVIA_ROUTINES_DIR/<name>/`) with:

- `routine.json`:
  - `name`: string matching `^[a-z][a-z0-9_]{2,40}$`, equal to the folder name.
  - `label`: short title, 1–40 characters.
  - `summary`: what this routine checks, 1–160 characters.
  - `version`: version string (e.g. `"1.0.0"`).
  - `author`: `"claude-code"` (the builder writes routines, never Rivia).
  - `connector`: an existing connector folder name under `tablet/connectors/`, or `null` for a standalone routine.
  - `runs`:
    - `{"type": "tool", "tool": "<name>", "args": {...}}`: `<name>` must be a known `"reads"` tool (acting tools are refused in R1).
    - or `{"type": "skill", "skill": "<name>"}`: `<name>` must be a valid skillbook skill.
    - or `{"type": "job", "job": "<name>"}`: `<name>` must stand in the fixed `JOBS` table in `core/rivia_routines.py` (core code Jordan's plan asked for, not a tool). Nothing outside that table can be named, and acting tools stay refused in routines.
  - `schedule` (New York time, `America/New_York`, exactly one key):
    - `{"daily_at": "HH:MM"}` (`00:00`–`23:59`);
    - or `{"weekly": {"days": ["mon", ...], "at": "HH:MM"}}` (weekdays `mon`..`sun`);
    - or `{"every_min": 60..1440}` (integer minutes).
  - Set `speak` to `true` to queue a topic with each note. It defaults to `false`. The server checks current presence, hard rules and switches when the phone requests turn context. The stored `speak_ok` flag cannot authorize speech.
  - Unknown keys anywhere in `routine.json` are rejected.
- `routine.md` (optional): extra plain-Markdown instruction for a skill routine (UTF-8, non-empty, at most 6,000 characters).

## Checker, switches, notes and practice runs (`core/rivia_routines.py`)

- **Checker (`check_routine`)**: pure code (never a model, never network). Validates schema, tool/skill references (refusing acting tools), schedule bounds, and runs the skillbook's banned-content scan on `label`, `summary`, and `routine.md` without echoing matched secrets.
- **Switches**: every valid routine registers a layer-10 switch `routine.<name>` that installs **OFF** (changed only via door `app_button`). A routine runs only when its switch is ON, its `connector` switch (if any) is ON, and for a skill routine the skill itself is visible.
- **Runner**: checks once a minute (`RIVIA_ROUTINES=0` keeps the background task off). Each due time runs at most once; missed runs while the server was down are logged as `"missed"` and never caught up. Calls run inside `rules.origin_context("routine")`, so hard rules such as `only_when_asked` apply.
- **Silent notes**: a routine never pushes or sends messages; it only writes a short note (`<= 600` characters) to `~/rivia/routines.db`. When the phone recently reported live/audio presence (`POST /phone/v1/turn/presence`, 2-minute TTL), the note is marked `"speak_ok": true`. Rivia reads waiting notes with `my_routine_notes()` (marks them seen; any untrusted note starts the 10-minute safety rule).
- **Gate 5 practice runs**: `tablet/ops/practice_run.py --routine NAME | --skill NAME | --tool NAME --args JSON` runs directly with `practice_mode` active (acting tools faked, no Confirm cards, no Google writes, no day-log rows, no live notes) and stores the JSON log in `routines.db` `practice_runs`.
