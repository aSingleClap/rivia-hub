# core/: the plumbing everything uses

Storage (rivia_store), time (rivia_time), Rivia's tool helpers (rivia_tools), the layer switches (rivia_toggles),
sign-in and tokens (rivia_auth, rivia_applogin), Google access (rivia_google), the calendar, sign-in check and
Drive backup (rivia_gcal; `rivia sched`), the plug-and-play connectors loader, kit, settings and compat layer (rivia_connectors, rivia_appkit, rivia_connector_settings, rivia_connector_compat), the skillbook (rivia_skillbook), per-connector rules and hard-rule checker (rivia_rules), the builder front door (rivia_builder), the [jobs runner](JOBS.md) and Gate 5 practice mode (rivia_routines and rivia_jobs), agent job risk checks (rivia_agent_risk), and the outside-text / notification taint state (rivia_taint).
Used by every other folder and by rivia_server.py.
Modules import each other by name (`import rivia_store`): rivia_paths.py / rivia.sh put this folder on the path.
Rules note (Claude review of PR #102): max_per_day counts a call when the rule guard lets it through, before the scope, outside-text and Confirm checks. A call that then waits on a Confirm card and is declined, lacks a Google permission, or is refused after outside text still uses one of that day's allowed calls. This is stricter, so it fails safe.
