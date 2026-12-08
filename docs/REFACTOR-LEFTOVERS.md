# Refactor Piece 3a: Scheduling / Places / Plan Leftovers Inventory

Complete, classified inventory of remaining scheduling, places/Zones, settings-store, approvals, and day-plan-scoring references across both repos after refactor piece 2 (server PRs #65, #67, #68, #69; app PR #13) and the two live follow-ups merged while this inventory was prepared.

**Snapshots audited (read-only):**
- **rivia-hub:** `origin/main` at `26204a6` (includes piece 2 PRs #65–#69, piece 3b PR #70, and piece 3d PR #71).
- **RIVIA-Official-App-:** `origin/main` at `4b86399` (merge of PR #13, build-124 / version 86).

**Classification legend:**
- **A** — Dead code (nothing calls it / always empty input) -> safe to delete.
- **B** — Stale comment, docstring, or doc/test-fixture wording only.
- **C** — Still needed on purpose (retirement guards, `DROP TABLE` migrations, live CLI/env hooks, temporary app v86 compatibility shims) -> keep.
- **D** — Needs Jordan's decision (behaviour, OAuth scope, or app/web user-visible change).

---

## Class D: Questions for Jordan

1. **6.3 quiet-day weight setting & card text (`rivia-hub` — `tablet/rivia_trust_settings.py:37,51-56,286,310,312`, `tablet/rivia_satisfaction.py:39-41,53,146-152,179-193`):**
   `is_quiet_good()` was retired in PR #70 because quiet good days needed day plans, yet `sat.quiet_weight` (*"A quiet day you followed and matched counts as..."*) is still an adjustable slider in Layer 6's 6.3 card, and 6.3's subtitle/labels/notes still talk about quiet days, `"good plan"`, and scheduler edits. Should we retire `sat.quiet_weight` (skip old saved edits via `RETIRED`), rewrite 6.3's copy to thumbs + words only, and leave `satisfaction()` scaling only already-stored `quiet` rows until they fade out?
2. **6.4 `LOCKED["only_her_misses"]` and note (`rivia-hub` — `tablet/rivia_trust_settings.py:70,313`):**
   `LOCKED["only_her_misses"]` (*"Only misses that were hers count against her."*) and `NOTES["6.4"]` (*"Only misses that were hers count. Outages are chance; your late leaving is yours."*) describe 6.2 day-plan blame attribution, which no longer happens (6.4 now reads only chat corrections). Should we remove `only_her_misses` and update `NOTES["6.4"]` to reflect chat corrections?
3. **`l6.score` toggle bound to deleted step `6.2` (`rivia-hub` — `tablet/rivia_toggles.py:114`):**
   The switch that gates Layer 6's minute tick (`RIVIA_TRUST_SHADOW`) is still attached to step `"6.2"`, titled `"Scoring her days"`, with soft dependency `("l5", S)` (from when 6.2 read `plan_days`). Because the app's Layer 6 card starts at `6.3`, there is no `6.2` tile for this switch. Should we move `l6.score` to the Layer 6 header (`step=None` or `"6.3"`), rename it (e.g. `"Layer 6: Trust & skills"`), and drop the obsolete Layer 5 dependency?
4. **Google OAuth calendar-write scope (`rivia-hub` — `tablet/rivia_google.py:26-29,37-40`, `tablet/rivia_gcal.py:41,382,469,631-632,1552-1554`, `tablet/rivia.sh:14`, `public/index.html:821`):**
   `SCOPE_CALENDAR_APP` (`calendar.app.created`, originally for `write_day`) is still required in `SCOPES_WRITE` / `scopes_complete` / `needs_relogin`. Today Rivia only reads primary Calendar (`calendar.events.readonly` for Layer 7 HMC shifts) and writes Drive (`drive.file` for backups). Should we drop `calendar.app.created` from required scopes and update the `"write/Drive"` wording (existing tokens remain valid without re-login), or keep it?
5. **Schedule vocabulary in `read_words()` (`rivia-hub` — `tablet/rivia_satisfaction.py:72-85`):**
   `WRONG_PHRASES` and `GOOD_PHRASES` still match `"good plan"`, `"bad plan"`, `"plan looks good"`, and `"wrong (?:time|place|day|ride|pin|route|order|shift|plan)"`. Keep `"good/bad plan"` as general conversational praise/correction, or prune schedule/place-only nouns (`ride`, `pin`, `route`)?
6. **Server Hub & Privacy Policy text (`rivia-hub` — `public/index.html:228,820,848`, `public/privacy.html:4`):**
   The Server Hub Status row still advertises `"Selftest"` and checks `st.selftest_ok` (which `hub_status` stopped sending when the planner selftest went away), and `public/privacy.html` still says Google Calendar is read *"so it can plan your schedule"*. OK to remove `"Selftest"` from the Hub page and update `privacy.html` to reflect shift-context reads?
7. **Drop retired 6.6 Trust & 6.7 Unlocks tiles in the app (`RIVIA-Official-App-` — `TrustLayerCard.kt:93-112,149,283-303`, `TrustLayerReadouts.kt:48-55,61,79-110`, `TabletTrustClient.kt:23-32,44-46,51,110,123-143,193-195,200,302-303`):**
   Server PR #70 retired 6.6/6.7 (`POST /app/trust/unlock` returns `410 retired`) and kept `RETIRED_TRUST` / `unlocks: {}` only for app v86. Confirm removing the 6.6/6.7 tiles and `setUnlock` and rewording 6.8's off-switch text from *"every unlock"* / *"trust"* to *"every skill"* / *"counting"* in the next app build (v87), after which the server's v86 shims can also be deleted.
8. **Stale user-visible step descriptions in Layer 5 & Layer 3 app cards (`RIVIA-Official-App-` — `ProgressTrendLayerCard.kt:96`, `AppraisalLayerCard.kt:79`):**
   Tile `5.7` still says *"The values in 5.2, 5.4 and 5.5 can be changed here"* (5.2 has no editable values left) and tile `3.1` still says *"her plan holding or missing"* (`plan_held` / `plan_missed` were removed in piece 2). OK to update both strings in the next app build?

---

## Already Done Since Piece 2 (PR #70 & PR #71)

Several starting points from the piece 3a brief have already been completed and deployed on `main` (`26204a6`):

- **Done in PR #70 (T002 — retire Layer 6 one-number trust & schedule unlocks):**
  - `tablet/rivia_trust.py`: removed `KIND_WEIGHTS`, `MISS_WEIGHTS`, `UNLOCKS`, `trust()`, `ladder()`, `set_unlock()`, `switched_on()`.
  - `tablet/rivia_trust_shadow.py`: removed `verdicts = []` (formerly line 83), `trust.trust()`, and `trust.ladder()`.
  - `tablet/rivia_satisfaction.py`: removed `is_quiet_good()`.
  - `tablet/rivia_area_confidence.py`: removed the `verdicts` argument from `confidence()` and `strikes()`.
  - `tablet/rivia_trust_settings.py`: retired `trust.*` and `unlock.*` settings (added `RETIRED = ("trust.", "unlock.")` skip guard).
  - `tablet/rivia_toggles.py`: removed `l6.6` / `l6.7` entries.
  - `tablet/rivia_trust_app.py`: `POST /app/trust/unlock` returns `410 retired`; `GET /app/trust` keeps minimal `RETIRED_TRUST` / `unlocks: {}` shims for app v86 only.
- **Done in PR #71 (T004 — remove `scheduler.db` one-time copy code):**
  - `tablet/rivia_store.py`: removed `MIGRATED_KEY`, `scheduler_db_path()`, `migrate_once()`, and updated header comments.
  - `tablet/rivia_tools.py` & `tablet/rivia_gcal.py`: removed `migrate=` arguments from `store.connect(...)`; updated `test_core_split.py` and `test_drive_backup.py` to assert a stray `scheduler.db` is ignored and untouched.
  - `tablet/rivia_time.py`: updated header comment to note `rivia_planner` is deleted.

---

## Repo 1: `rivia-hub` (`origin/main` at `26204a6`)

| File:Line | Hit | Class | Reason | Tests covering it |
|---|---|---|---|---|
| `docs/SCHEDULER-ROADMAP.md:1-361` | Full historic scheduler/places/approvals/`write_day`/`scheduler.db` spec (top banner at `:3` marks it removed Dec 6) | **C** | Explicitly kept as historical design record with a clear removal banner. | None |
| `public/index.html:228,820,848` | Status row subtitle `"Selftest, Google sign-in..."` and `st.selftest_ok` checks | **D** | Planner selftest is gone (`hub_status` omits `selftest_ok`); user-visible Hub UI change (see D6). | `tablet/test_hub.py`, `tablet/test_hub_mcp.py` |
| `public/index.html:821` | `"signed in, write scopes complete"` / `"needs re-login for write/Drive"` | **D** | Tied to whether `calendar.app.created` remains required (see D4). | `tablet/test_hub.py` |
| `public/privacy.html:4` | `"read your calendar events so it can plan your schedule"` | **D** | Public-facing text still claims schedule planning instead of shift context (see D6). | None |
| `tablet/rivia:2` | `# rivia: thin wrapper so 'rivia sched ...' and the other rivia.sh commands work` | **C** | Matches kept `rivia sched` subcommand. | None |
| `tablet/rivia.sh:14-17,188-236,292` | `rivia sched` subcommand (`google-login`, `events`, `signin-check`, `backup`) and helper functions | **C** | Kept on purpose (coordinator decision): Antigravity's daily backup (`~/bin/rivia-agy-backup`) and Google CLI commands invoke `rivia sched`. Note: `:14` `"Calendar read + write"` depends on D4. | `tablet/test_gcal.py`, `tablet/test_signin_check.py`, `tablet/test_drive_backup.py` |
| `tablet/rivia.sh:21,297` | `rivia body plan` -> `python rivia_progress.py` | **C** | Live CLI shortcut for Layer 5 chat-day trend readout (help text already updated to chat days). | `tablet/test_progress.py` |
| `tablet/rivia_admin.py:56-59,70` | `_selftest_status()` returns `{"scheduling": "removed"}` | **C** | Intentional status marker checked by `hub_status` tests so clients know scheduling/selftest was removed. | `tablet/test_core_split.py`, `tablet/test_admin_door.py` |
| `tablet/rivia_admin.py:63` | `hub_status()` docstring `"Tablet hub status: clock, selftest, ..."` | **B** | Stale docstring still lists `selftest`. | `tablet/test_admin_door.py` |
| `tablet/rivia_appraisal.py:561` | Comment `# Dec 6 (refactor piece 2): her day plans held / missed went with scheduling` | **B** | Historical removal comment; no dead code remains. | `tablet/test_appraisal.py` |
| `tablet/rivia_appraisal_settings.py:78` | `LOCKED["plans"]`: `"Your day plan, times, directions and lists are never reworded."` | **C** | Intentional Layer 3 safety rule ("Leave plans alone") protecting any factual times/plans/lists in chat from rewording. | `tablet/test_appraisal_settings.py`, `tablet/test_expression.py` |
| `tablet/rivia_area_confidence.py:11-12,16-18` | Header comments mentioning `"ride between the farm and home"`, `"a late arrival"`, `"misses 6.2 says are hers"`, `"bad ride data"`, `"your late leaving"` | **B** | Stale header comments from before day-plan areas and verdicts were removed (verdicts arg itself: **done in PR #70**). | `tablet/test_area_confidence.py` |
| `tablet/rivia_body_collect.py:19-22,35,43,166,186` | Comments referencing `"plan-accuracy trend"`, `"reads the scheduler's files read-only"`, `"judges her plans"`, `"the plan checks"`, `"when Step 6 judged plans"` | **B** | Stale comments; collector no longer reads any scheduler files or judges plans. | `tablet/test_body_collect.py` |
| `tablet/rivia_body_collect.py:80,173,176` | `RIVIA_PLAN_SHADOW` mention in `loop_enabled()` docstring; `out["plan"]` / `out["plan_error"]` dict keys | **C** | `RIVIA_PLAN_SHADOW` is kept (coordinator decision); `out["plan"]` is the Step 5 tick summary key tested by callers. | `tablet/test_body_collect.py`, `tablet/test_progress.py`, `tablet/test_toggles.py` |
| `tablet/rivia_body_signals.py:60,64` | `BODY_CODES` includes `"selftest_failed"` and comment mentions `place_exists`, `need_estimate`, `"scheduling's planner selftest"` | **A** / **B** | `"selftest_failed"` can never be emitted now that the planner selftest is deleted (harmless in frozenset, safe to remove once old `calls` rows age out); `:60` comment is stale. | `tablet/test_body_signals.py` |
| `tablet/rivia_expression.py:10,45-52,68-73` | `PLAN_PATTERNS`, `PLACES`, `ACTIONS` ("Leave plans alone" + 3.8 fact-check word lists) | **C** | Needed on purpose: general factual-reply protection against Flash rewording times, schedules, lists, directions, or place names in chat. | `tablet/test_expression.py` |
| `tablet/rivia_expression.py:67` | Comment `# His places, in lower case (the ones Steps 5 and 6 score him on, plus everyday ones)` | **B** | Stale comment (Steps 5 and 6 no longer score places). | `tablet/test_expression.py` |
| `tablet/rivia_gcal.py:41,382,469,631-632,1552-1554` | `SCOPE_CALENDAR_APP` re-export, `NOTIFY_SCOPE_CONTENT`, `"Drive and calendar write scopes"`, `google-login --write` | **D** | Requests `calendar.app.created` originally added for `write_day` (see D4). | `tablet/test_gcal.py`, `tablet/test_signin_check.py` |
| `tablet/rivia_gcal.py:132,281,331,381,586` | CLI usage/error strings referencing `rivia sched ...` | **C** | Matches kept `rivia sched` subcommand. | `tablet/test_gcal.py`, `tablet/test_signin_check.py` |
| `tablet/rivia_gcal.py:399-400,456-457,586,840` | Docstrings/comments citing `plan_day`, `"5:30 AM auto-write job"`, `"7b auto-write job"`, `"after-ride backup"`, `"light backup after each ride"` | **B** | Stale docstrings/comments from deleted scheduling and ride hooks. | `tablet/test_signin_check.py`, `tablet/test_drive_backup.py` |
| `tablet/rivia_gcal.py:497-504` | `STATE_DB = "backup-state"` (`scheduler.db` migration removed) | **C** | **Done in PR #71**: `backup-state.db` stands alone with no `scheduler.db` copy; comment notes Dec 7 retirement. | `tablet/test_core_split.py`, `tablet/test_drive_backup.py` |
| `tablet/rivia_gcal.py:594` | `def plan_window(first_day, last_day, ...)` | **C** | Active helper used by `run_signin_check()` (`:617`); only the function name is legacy. | `tablet/test_signin_check.py`, `tablet/test_gcal.py` |
| `tablet/rivia_gcal.py:822-825,864-871,881,1123-1124,1216,1402` | `RETIRED_DBS`, `RETIRED_CODE`, `_retired_file()`, `f != "places.json"` backup exclusions | **C** | Essential safety guards so retired DBs, `places.json`, and `.bak` copies of deleted modules never upload to Drive or the History Ledger. | `tablet/test_drive_backup.py` |
| `tablet/rivia_gcal.py:1120` | Comment mentioning `trust_*.json` in `~/rivia` archive | **C** | Still archives `trust_overrides.json`, `trust_kill.json`, etc. (note: any leftover `trust_unlocks.json` on disk is also still archived unless excluded). | `tablet/test_drive_backup.py` |
| `tablet/rivia_google.py:1-3` | Header comment `"shared by core and scheduling... scheduling (rivia_gcal.py)"` | **B** | Stale comment; scheduling is deleted and `rivia_gcal.py` is calendar-read + Drive backup. | `tablet/test_gcal.py`, `tablet/test_app_login.py` |
| `tablet/rivia_google.py:26-29,36-40` | `SCOPE_CALENDAR_APP`, `SCOPES_WRITE`, `FIX_LOGIN`, `FIX_RELOGIN` | **D** / **C** | `FIX_LOGIN` (`rivia sched google-login`) is **C** (kept CLI); `SCOPE_CALENDAR_APP` / `"calendar write scopes"` in `SCOPES_WRITE` & `FIX_RELOGIN` is **D** (see D4). | `tablet/test_gcal.py`, `tablet/test_signin_check.py` |
| `tablet/rivia_memory.py:34` | `# Jordan's day (was rivia_plan_score.TZ until Dec 6)` | **B** | Minor historical inline comment referencing deleted module. | `tablet/test_memory.py` |
| `tablet/rivia_progress.py:19-21` | Header comment `"Scheduling is parked, so there are no plan runs to limit"` | **B** | Stale comment ("parked" -> deleted). | `tablet/test_progress.py` |
| `tablet/rivia_progress.py:42-43` | `drop table if exists plan_days;` in `SCHEMA` | **C** | Intentional `DROP TABLE` migration for older `body.db` files. | `tablet/test_progress.py` |
| `tablet/rivia_progress.py:51-53` | `enabled()` reads `RIVIA_PLAN_SHADOW` | **C** | Kept on purpose (coordinator decision): active Layer 5 env kill switch. | `tablet/test_progress.py`, `tablet/test_toggles.py` |
| `tablet/rivia_progress.py:173` | Unused `folder=None` parameter on `shadow_tick(con, now, body_share=..., folder=None)` | **A** | Left over from reading scheduler files; never referenced in body and no caller passes it. | `tablet/test_progress.py`, `tablet/test_progress_settings.py` |
| `tablet/rivia_progress_app.py:7` | Header comment lists `"piece:5.2"` as a reset target | **B** | Stale comment; piece `5.2` has no adjustable settings since piece 2. | `tablet/test_progress_settings.py` |
| `tablet/rivia_progress_settings.py:11,14,17` | Header comments mentioning `rivia_gap`, `"5.2" daily gap`, and `"weights of the scores that are on add up to 100"` | **B** | Stale header comments; `rivia_gap` and 5.2 score weights were deleted in piece 2. | `tablet/test_progress_settings.py` |
| `tablet/rivia_progress_settings.py:244,253` | `RETIRED = ("scores.", "metrics.", "limits.plan_run.", "limits.day_score.", "goals.plan_run.", "goals.day_score.")` | **C** | Intentional compatibility guard so older `progress_overrides.json` entries don't fail loading. | `tablet/test_progress_settings.py` |
| `tablet/rivia_satisfaction.py:6-32,56` | Header comments describing unlocks, schedule-matching quiet days, scheduler edits, farm/gym/ride/rule area parsing; stray comment at `:56` above `FeedbackError` | **B** | Stale comments from before piece 2 and PR #70 (`is_quiet_good()` itself: **done in PR #70**). | `tablet/test_satisfaction.py` |
| `tablet/rivia_satisfaction.py:39-41,53,146-152,179-193` | `SOURCES["quiet"]`, `VALUES["quiet"]`, `QUIET_WEIGHT`, `trust_feedback_quiet` unique index, `add()` quiet handling, `satisfaction(..., quiet_weight=...)` | **D** / **C** | `satisfaction()` reading already-stored `quiet` rows so they fade out is **C**; keeping `quiet` writable and `QUIET_WEIGHT` tunable via `sat.quiet_weight` is **D** (see D1). | `tablet/test_satisfaction.py`, `tablet/test_trust_settings.py` |
| `tablet/rivia_satisfaction.py:63-66,141` | `area_from_text()` always returns `"chat"`, but `:141` error says `"area must look like arrive:farm, ride:farm|home or chat"` | **B** | Stale validation error message referencing retired area formats. | `tablet/test_satisfaction.py` |
| `tablet/rivia_satisfaction.py:72-85` | `WRONG_PHRASES` / `GOOD_PHRASES` include `"good plan"`, `"bad plan"`, `ride`, `pin`, `route`, `shift` | **D** | Behaviour-affecting phrase list for `/app/trust/words` (see D5). | `tablet/test_satisfaction.py`, `tablet/test_trust_app.py` |
| `tablet/rivia_satisfaction.py:168-172` | `def said_anything(con, day_s)` | **A** | Dead code: nothing in production calls it since `is_quiet_good()` was removed in PR #70 (only `test_satisfaction.py:59,64` calls it). | `tablet/test_satisfaction.py` |
| `tablet/rivia_server.py:39-45,52,62,68` | `SCHEDULING = {"loaded": False, "error": "removed"}`, `load_parts()` returning `None`, unused `sched = build_doors()` | **A** / **C** | `SCHEDULING` is asserted by `test_core_split.py:157,163` (**C** until that assertion is dropped); `load_parts()` and `sched` return plumbing are dead stubs (**A**). | `tablet/test_core_split.py` |
| `tablet/rivia_server.py:135` | `start_body_collector()` docstring cites `RIVIA_PLAN_SHADOW` | **C** | Matches kept `RIVIA_PLAN_SHADOW` env var. | `tablet/test_toggles.py` |
| `tablet/rivia_server.py:214-215,227-228` | `progress_routes()` docstring lists `"scores, weights"`; `trust_routes()` docstring lists `"trust, ... the unlocks you switch by hand"` | **B** | Stale docstrings after piece 2 and PR #70. | `tablet/test_progress_settings.py`, `tablet/test_trust_app.py` |
| `tablet/rivia_skills.py:40,70-71` | `:40` `(was rivia_plan_score.TZ until Dec 6)`; `:70-71` note on `"Jordan's own schedule settings tool"` | **B** | Minor historical comments. | `tablet/test_skills.py` |
| `tablet/rivia_store.py:6-8` | Historical note on retired `places.db`, `approvals.db`, `scheduler.db` and `migrated_from_scheduler` | **C** | **Done in PR #71**: all `scheduler.db` migration code removed; comment documents harmless legacy meta key. | `tablet/test_core_split.py` |
| `tablet/rivia_time.py:2` | `# Moved out of rivia_planner.py in the core split (rivia_planner is now deleted).` | **B** | Historical comment (updated in PR #71); harmless. | `tablet/test_core_split.py` |
| `tablet/rivia_toggles.py:17,103` | `l5` switch bound to `env="RIVIA_PLAN_SHADOW"` | **C** | Kept on purpose (coordinator decision). | `tablet/test_toggles.py` |
| `tablet/rivia_toggles.py:114` | `_p("l6.score", 6, "6.2", "Scoring her days", "switch", needs=[("l5", S)], ...)` | **D** | Still attached to deleted step `6.2`, labelled `"Scoring her days"`, and dependent on `l5` (see D3). | `tablet/test_toggles.py` |
| `tablet/rivia_tools.py:2-5` | Header comment `"Each part of Rivia (places, scheduling) registers its actions... Action ids such as 'sched.arrival'"` | **B** | Stale header comment (line `:74` already notes none register since Dec 6). | `tablet/test_core_split.py` |
| `tablet/rivia_tools.py:45-52,108-109` | `RETIRED` / `RETIRED_NAMES` list of 11 scheduling/place tools deleted on every `seed_tools()` | **C** | Intentional guard purging retired tool rows from older `core.db` files on open. | `tablet/test_core_split.py`, `tablet/test_admin_door.py`, `tablet/test_public_e2e.py` |
| `tablet/rivia_trend.py:1,8,13,31,131` | Header & docstring describing `"the gap between her plans and Jordan's real day"`, `"scheduling is parked as of Nov 23"`, `"her plans getting better"` | **B** | Stale comments/docstrings; `trend()` now operates on chat-day gaps. | `tablet/test_trend.py` |
| `tablet/rivia_trend_mood.py:1,6,19-23,35` | Header describing `"plan-accuracy trend"`, `"scheduling my day"`, `"arrivals don't log"`, `"plan misses"`, `"moves no plan"` | **B** | Stale comments; module now colors mood from chat-day trend. | `tablet/test_trend_mood.py` |
| `tablet/rivia_trust.py:26` | `UNLOCK_FILE = "trust_unlocks.json"` (unused in production; comment notes left on disk, never read) | **A** / **C** | Old trust/unlock code **done in PR #70**; constant is only imported by `test_trust.py:41` to verify the file stays untouched. | `tablet/test_trust.py` |
| `tablet/rivia_trust_app.py:48` | `# Jordan's day (was rivia_plan_score.TZ until Dec 6)` | **B** | Minor historical comment. | `tablet/test_trust_app.py` |
| `tablet/rivia_trust_app.py:52,62-68,94-95,111-112,118,276-278,343` | `UNLOCK_PATH`, `RETIRED_TRUST`, `RETIRED_UNLOCK_WORDS`, `"trust"`, `"unlocks": {}`, `"days": []`, `handle_unlock()` (`410 retired`) | **C** | Temporary compatibility shims kept for app v86 (updated in PR #70); safe to delete once app v87 removes 6.6/6.7 tiles (see D7). | `tablet/test_trust_app.py` |
| `tablet/rivia_trust_settings.py:14,37,51-56,70,286,310,312,313` | `sat.quiet_weight` setting, `LOCKED["only_her_misses"]`, `sat_tune()` `quiet_weight`, plus 6.3/6.4 card labels & `NOTES` citing quiet days, `"good plan"`, edits, outages, late leaving | **D** | App-visible setting, locked line, and card notes describing retired scheduling/quiet-day behaviour (see D1 & D2). | `tablet/test_trust_settings.py`, `tablet/test_trust_app.py` |
| `tablet/rivia_trust_settings.py:64,154` | `RETIRED = ("trust.", "unlock.")` skip guard in `overrides()` | **C** | Intentional guard added in PR #70 so old `trust_overrides.json` files still load cleanly. | `tablet/test_trust_settings.py` |
| `tablet/rivia_trust_shadow.py:1,39` | `:1` `"Step 6.1 to 6.8 tied together"`; `:39` docstring cites `RIVIA_PLAN_SHADOW` | **B** / **C** | `:1` `"6.1 to 6.8"` is stale (**B**; 6.1/6.2/6.6/6.7 are gone); `:39` matches kept `RIVIA_PLAN_SHADOW` (**C**). | `tablet/test_trust_shadow.py` |
| `tablet/rivia_trust_shadow.py:32-35` | `drop table if exists trust_predictions; drop table if exists trust_days;` | **C** | Intentional `DROP TABLE` migration for older `body.db` files. | `tablet/test_trust_shadow.py` |
| `tablet/rivia_trust_shadow.py:64` | `_same()` skips `"judged"` key | **A** | Dead key name from retired 6.2 day-plan judging; harmless to remove. | `tablet/test_trust_shadow.py` |
| `tablet/rivia_trust_shadow.py:68` | Unused `folder=None` parameter on `shadow_tick(con, now, folder=None)` | **A** | Left over from reading scheduler files; never referenced and no caller passes it (`verdicts = []` itself: **done in PR #70**). | `tablet/test_trust_shadow.py`, `tablet/test_trust_app.py` |
| `tablet/test_appraisal.py:173,185`, `tablet/test_appraisal_app.py:139` | Synthetic call names (`plan_day`, `find_place`), `"Leave by 6:15"` sample reply, and guard asserting `plan_held`/`plan_missed` are gone | **C** / **B** | `:185` is an active regression guard (**C**); `:173` and `test_appraisal_app.py:139` are synthetic fixture strings (**B**). | Self |
| `tablet/test_body_collect.py:114`, `tablet/test_body_signals.py:135`, `tablet/test_goal_limits.py:168-169`, `tablet/test_health.py:55-57`, `tablet/test_hub_mcp.py:91` | Synthetic test fixtures using retired names (`app_places`, `planner selftest`, `ride_time`, `plan_day`, `write_day`, `selftest_ok`) | **B** | Harmless synthetic fixture names in tests; can be freshened if touching those tests. | Self |
| `tablet/test_core_split.py:31-172,210-234` | Regression guards for ignored `scheduler.db`, `DELETED` module set, no retired DBs/tools, `scheduling == "removed"` | **C** | Active regression guards (updated in PR #71). | Self |
| `tablet/test_drive_backup.py:55-134,402-660` | Regression guards for `RETIRED_DBS`, `RETIRED_CODE`, `places.json`, `scheduler.db` untouched | **C** | Active backup-safety regression guards (updated in PR #71). Note: `:70,487` still include `trust_unlocks.json` as an archived state file. | Self |
| `tablet/test_progress.py:6,21,109-115,187-190`, `tablet/test_progress_settings.py:68-72,128-130,184-192` | Regression guards for `plan_days` drop, `RIVIA_PLAN_SHADOW`, and `RETIRED` progress settings | **C** | Active regression guards for migrations, kept env var, and retired settings skip. | Self |
| `tablet/test_satisfaction.py:5,59-67,79,95-112` | Regression checks for retired `is_quiet_good`, `said_anything`, `quiet_weight`, `"Good plan"` phrases | **C** / **A** | `:67` guard is **C**; `:59,64` (`said_anything`) can go with `said_anything()` (**A**); `:79` / `:95-112` track D1/D5. | Self |
| `tablet/test_signin_check.py:64,385` | Historical comment on `scheduler.db` (`:64`) and import guard against deleted scheduling/places modules (`:385`) | **B** / **C** | `:64` comment is **B**; `:385` import guard is **C**. | Self |
| `tablet/test_skills.py:72-84,97,126-152,182-256,283` | Synthetic skill-tree fixtures using `ride_time`, `plan_day`, `app_open`, `delete_pin`, `change_schedule_setting` | **B** | Harmless synthetic tool names exercising generic tool-skill logic. | Self |
| `tablet/test_skills.py:275` | Comment `# the tick makes plan_days first` | **B** | Factually stale comment (`progress.SCHEMA` drops `plan_days`). | Self |
| `tablet/test_toggles.py:324-340,509,530` | `FakeProgress` creates/writes fake `plan_days` table; `FakeTrust` returns `{"judged": 0, "trust": {"value": 0.2}, ...}` | **B** | Stale mock implementation in tests (real `rivia_progress` drops `plan_days` and `rivia_trust_shadow` omits `judged`/`trust`). | Self |
| `tablet/test_trust.py:38-44,74-75,90`, `tablet/test_trust_app.py:99-100,141-175,193`, `tablet/test_trust_settings.py:40-66,94-102`, `tablet/test_trust_shadow.py:56-62,84-88` | Regression guards for retired 6.6/6.7, `trust_predictions`/`trust_days` drop, `410` unlock route, `RETIRED` settings; `test_trust.py:75` still lists `"rivia_predict"` in `step6` import guard | **C** / **B** | Active PR #70 regression guards (**C**); `"rivia_predict"` in `test_trust.py:75` is a harmless leftover module name (**B**); `sat.quiet_weight` assertions follow D1. | Self |

---

## Repo 2: `RIVIA-Official-App-` (`origin/main` at `4b86399`, `app/src/`)

| File:Line | Hit | Class | Reason | Tests covering it |
|---|---|---|---|---|
| `app/src/main/AndroidManifest.xml:13-14` | Comment noting location/exact-alarm/boot permissions were removed with Zones | **C** | Intentional documentation preventing re-adding removed permissions. | None |
| `app/src/main/assets/config/hard_rules.json:5,16,28` | Legacy comments/effects mentioning Watch tap / riding / verdict in bundled rule metadata | **B** | Historical rule-design metadata from earlier Watch/helmet spec (not active scheduling code). | `Pass1LayersTest.kt` |
| `app/src/main/java/com/example/MainActivity.kt:72` | Comment noting location permission gate was removed with Zones | **C** | Intentional note explaining why no location gate runs on launch. | None |
| `app/src/main/java/com/example/data/RiviaDatabase.kt:242-329,347-359` | `MIGRATION_7_8`, `MIGRATION_8_9`, `MIGRATION_9_10` (create `schedule_alerts`, `zone_configs`, `zone_events`, `pending_arrival_calls`) and `MIGRATION_12_13` (`DROP TABLE IF EXISTS` for all four) | **C** | Required Room migration chain so devices upgrading from older DB versions drop the Zones/alarm tables cleanly without losing chats. | `MigrationTemperamentTest.kt` |
| `app/src/main/java/com/example/network/GeminiInteractionsClient.kt:423-428,631` | `!toolDef.name.startsWith("app_")` filter and comment `(the phone's own place tools)` | **C** / **B** | The `app_` prefix guard (`:428,631`) is **C** (defensive guard against exposing internal `app_*` tools to Gemini); the `"(the phone's own place tools)"` comment (`:424`) is **B**. | None |
| `app/src/main/java/com/example/network/TabletProgressClient.kt:29` | KDoc example `"e.g. 'scores.plan_held.weight'"` | **B** | Stale KDoc example referencing retired day-plan weight path. | None |
| `app/src/main/java/com/example/network/TabletTrustClient.kt:17,43,247,252,288,301,305` | Comments/KDoc citing `"unlocks you switch by hand"`, `"scheduling parked"`, `"pick the area (6.3)"`, `"good plan"`, `"every unlock off, trust starts over"` | **B** | Stale comments after piece 2 and server PR #70. | `SkillTreeTest.kt`, `MemorySuiteTest.kt` |
| `app/src/main/java/com/example/network/TabletTrustClient.kt:23-32,44-46,51,110,123-143,193-195,200,302-303` | `TrustUnlock`, `TrustSnapshot.trust`/`trustStart`/`trustDays`/`unlocks`, JSON parsing for `trust`/`unlocks`, and `setUnlock()` (`POST /app/trust/unlock`) | **D** | Client half of retired 6.6/6.7; server now returns fixed retired values and `410` on `/unlock` (remove in app v87 per D7). | `SkillTreeTest.kt` (`parseSnapshot` smoke test) |
| `app/src/main/java/com/example/network/TabletTrustClient.kt:38,54,148-163,203` | `TrustDay`, `TrustSnapshot.days`, and `days` JSON parsing | **A** | Dead code: server always sends `"days": []` and no UI tile reads `snap.days` anymore (`shows = "days"` is unreachable). | `SkillTreeTest.kt` (`parseSnapshot` smoke test) |
| `app/src/main/java/com/example/ui/screens/AppraisalLayerCard.kt:58,112,125,181` | `"Leave plans alone"` copy and `"skipped_plan" -> "Plan or times, left alone"` | **C** | Active Layer 3 UI copy matching `rivia_expression.py`'s kept factual-reply protection. | None |
| `app/src/main/java/com/example/ui/screens/AppraisalLayerCard.kt:79` | Tile `3.1` description still lists `"her plan holding or missing"` | **D** | Stale user-visible description (`plan_held` / `plan_missed` removed from `rivia_appraisal.py` in piece 2; see D8). | None |
| `app/src/main/java/com/example/ui/screens/ProgressTrendLayerCard.kt:96` | Tile `5.7` description `"The values in 5.2, 5.4 and 5.5 can be changed here."` | **D** | Stale user-visible description (`5.2` has no adjustable values left; see D8). | None |
| `app/src/main/java/com/example/ui/screens/TrustLayerCard.kt:52-57` | Header comments describing `/app/trust/unlock` and switching unlocks on in shadow | **B** | Stale header comments after server PR #70. | None |
| `app/src/main/java/com/example/ui/screens/TrustLayerCard.kt:93-106,149,283-293` | `6.6 Trust` and `6.7 Unlocks` tiles (`trust_step_6_6`, `trust_step_6_7`), `setUnlock()`, unlock confirmation dialog | **D** | Retired 6.6/6.7 UI still rendered in app v86; server PR #70 already retired both (remove in app v87 per D7). | None |
| `app/src/main/java/com/example/ui/screens/TrustLayerCard.kt:108-112,297-300` | `6.8 Off switch` description and confirm dialog say `"every unlock off and starts trust over"` / `"Unlocks can be switched on again"` | **D** | User-visible text should describe skills back to asking first and counting starting over (see D7). | None |
| `app/src/main/java/com/example/ui/screens/TrustLayerReadouts.kt:48-55,61,79-105` | `trustStateWords()`, `onUnlock`, `"trust"` and `"unlocks"` readout branches | **D** | Companion UI to retired 6.6/6.7 tiles (remove with `TrustLayerCard.kt` in app v87 per D7). | None |
| `app/src/main/java/com/example/ui/screens/TrustLayerReadouts.kt:65-70` | `"days"` branch rendering `snap.days` (`"No judged days yet."`, `"quiet day"`) | **A** | Dead code: no `TrustSubStep` sets `shows = "days"`, and server always returns `"days": []`. | None |
| `app/src/main/java/com/example/ui/screens/TrustLayerReadouts.kt:109` | `"Off switch is ON: every unlock is off"` | **D** | User-visible wording still says `"every unlock"` instead of skills (see D7). | None |
| `app/src/main/java/com/example/ui/screens/TrustThumbs.kt:34,38` | Comments mentioning `"quiet day" half point` and `("good plan")` | **B** | Stale comments (quiet days retired; `"good plan"` is legacy example). | None |
| `app/src/main/java/com/example/viewmodel/RiviaViewModel.kt:1244` | `private var pinApprovalPollJob: Job? = null` | **A** | Dead code: completely unused field left over from Zones pin-approval polling. | None |
| `app/src/main/java/com/example/viewmodel/RiviaViewModel.kt:1291-1300` | `WorkManager.cancelUniqueWork(...)` for `rivia_zone_fallback_15m`, `rivia_zone_daily_refresh`, `rivia_flush_pending_arrivals` | **C** | Intentional upgrade cleanup so devices updating from pre-v86 cancel orphaned WorkManager jobs. | None |
| `app/src/main/java/com/example/viewmodel/RiviaViewModel.kt:4135,4180,4213` | `!it.name.startsWith("app_")` tool-cache filter | **C** | Defensive guard keeping any internal `app_*` MCP tools out of Gemini's tool list. | None |
| `app/src/test/java/com/example/MigrationTemperamentTest.kt:26,111-112` | Test asserting `MIGRATION_12_13` drops `schedule_alerts`, `zone_configs`, `zone_events`, `pending_arrival_calls` | **C** | Active migration regression test. | Self |
| `app/src/test/java/com/example/SkillTreeTest.kt:21-26,36-42` | Synthetic JSON fixture using `tool:ride_time` and `tool:delete_pin` | **B** | Harmless synthetic tool names testing `parseSkills()`. | Self |

---

## Suggested Next Pieces

1. **Piece 3c (App v87 — D7 + D8 + App Class A/B):**
   Drop the retired `6.6 Trust` and `6.7 Unlocks` tiles, `TrustUnlock`, `setUnlock()`, and dead `TrustDay` / `"days"` readout; update `6.8` off-switch copy to skills; fix `ProgressTrendLayerCard.kt:96` (drop `5.2`) and `AppraisalLayerCard.kt:79` (drop `plan holding or missing`); delete unused `RiviaViewModel.pinApprovalPollJob` (`:1244`) and stale comments.
2. **Piece 3e (Server — after Jordan answers D1–D5):**
   - Apply Jordan's calls on `sat.quiet_weight` (D1), `LOCKED["only_her_misses"]` & 6.4 note (D2), re-homing/renaming `l6.score` off step `6.2` (D3), dropping `calendar.app.created` from `SCOPES_WRITE` (D4), and `read_words()` vocabulary (D5).
   - Bundle the safe server Class A cleanups: delete `rivia_satisfaction.said_anything()`, unused `folder=None` params on `rivia_progress.shadow_tick` & `rivia_trust_shadow.shadow_tick`, dead `"judged"` key in `rivia_trust_shadow._same`, dead `load_parts()` stub in `rivia_server.py`, and `"selftest_failed"` in `rivia_body_signals.py`.
3. **Piece 3f (Server — after App v87 is installed on Jordan's phone):**
   Remove the temporary app-v86 shims in `rivia_trust_app.py` (`RETIRED_TRUST`, `"unlocks": {}`, `"days": []`, `UNLOCK_PATH` / `handle_unlock`) and `rivia_trust.UNLOCK_FILE`.
4. **Piece 3g (Web/Docs + Stale comments sweep — D6 + Server Class B):**
   Apply Jordan's call on `public/index.html` ("Selftest") and `public/privacy.html` (D6), and freshen stale comments/mock fixtures in `rivia_area_confidence.py`, `rivia_body_collect.py`, `rivia_gcal.py`, `rivia_google.py`, `rivia_progress*.py`, `rivia_satisfaction.py`, `rivia_server.py`, `rivia_tools.py`, `rivia_trend*.py`, `test_toggles.py`, and `test_skills.py`.

---

## Resolved Since This Inventory (Dec 7, piece 3e)

- **Class A and B (PR #73, merge `ddf5089`):** dead code removed (`said_anything`, the two `folder=None` params, `"judged"`, `load_parts()`, `"selftest_failed"`); stale server comments and synthetic test fixtures freshened; `test_style_app.py` race fixed.
- **D1:** `sat.quiet_weight` retired (saved edits are skipped via `RETIRED`); nothing can write a `quiet` row; `satisfaction()` still reads stored ones so they fade out.
- **D2:** `LOCKED["only_her_misses"]` became `only_your_corrections`; the 6.3 and 6.4 labels and notes describe only your thumbs, your words and your corrections.
- **D3:** `l6.score` keeps its id, moves to step `6.3`, is labelled "Scoring hallucinations and rule-following", and no longer waits softly on Layer 5.
- **D3 follow-up (Dec 7, Jordan 9:59 PM):** `l6.score` now scores only how much she makes things up (the dream accuracy grade, your words about a wrong or made-up answer, Flash corrections) and how well she follows her prompts and rules (the dream on-instruction grade, your words about a forgotten or ignored rule). Thumbs, praise, tool results, style reactions, pattern answers and the satisfaction number are not scored; they are still collected for Layer 5 and other layers. `sat.words_weight` retired. 
- **D5 fix (Dec 7, Jordan 10:08 PM):** a phrase counts only when it is aimed at her or her last answer. Bare "great", "perfect", "awesome", "excellent" (and the like), "try again", "made-up" and "making it up" are gone; "that/this ..." phrases ("that's perfect", "this doesn't work", "that's wrong") count only right after her reply (reply_text sent, within 30 minutes) or with her name in the message; phrases that name her or the speaker ("you made that up", "I already told you", "thanks") count on their own.
- **D4:** `calendar.app.created` is no longer requested or required; the calendar is read-only and the sign-in needs only `calendar.events.readonly` and `drive.file`. An older token that still has the extra scope is fine.
- **D5:** `WRONG_PHRASES` and `GOOD_PHRASES` rebuilt around general thanks and approval versus correction and complaint about her answers; the scheduling words are gone.
- **D6 (PR #76, T016):** the Selftest row, its subtitle word and the selftest_ok checks are gone from `public/index.html`; `public/privacy.html` says the calendar is read-only (`calendar.events.readonly`) for shift and day context and that `drive.file` covers the backup files Rivia creates. Deployed by Workers Builds on merge to main (https://rivia-hub.jkai3238.workers.dev).
- **Still open:** piece 3f (the app-v86 shims, after app v88 is on the phone).
