# core/: the plumbing everything uses

Storage (rivia_store), time (rivia_time), Rivia's tool helpers (rivia_tools), the layer switches (rivia_toggles),
sign-in and tokens (rivia_auth, rivia_applogin), Google access (rivia_google), the calendar, sign-in check and
Drive backup (rivia_gcal; `rivia sched`), the plug-and-play apps loader, kit and settings (rivia_apps, rivia_appkit, rivia_apps_settings), the skillbook (rivia_skillbook), per-plugin rules and hard-rule checker (rivia_rules), and the outside-text / notification taint state (rivia_taint).
Used by every other folder and by rivia_server.py.
Modules import each other by name (`import rivia_store`): rivia_paths.py / rivia.sh put this folder on the path.
