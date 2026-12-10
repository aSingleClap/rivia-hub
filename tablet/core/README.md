# core/: the plumbing everything uses

Storage (rivia_store), time (rivia_time), Rivia's tool helpers (rivia_tools), the layer switches (rivia_toggles),
sign-in and tokens (rivia_auth, rivia_applogin), Google access (rivia_google) and the calendar, sign-in check and
Drive backup (rivia_gcal; `rivia sched`). Used by every other folder and by rivia_server.py.
Modules import each other by name (`import rivia_store`): rivia_paths.py / rivia.sh put this folder on the path.
