# apps/: plug-and-play tool folders for Rivia

Each app is a subfolder (`apps/<name>/`) with `manifest.json`, one Python module (siblings cannot import each other yet), and its own `tests/`.
Tool functions must be plain sync functions without `*args` or `**kwargs`; every `acts` tool must declare a matching `summary_fn` for phone Confirm cards, and tools may return `"log": {"note", "details"}` for the day log.
An app's data lives only in `~/rivia/apps/<name>/`, created on first use through the kit (backed up to Drive unless listed in `PRIVATE_APP_DBS` in `core/rivia_gcal.py`, e.g. `notifications/lines.db`); Google calls go only through `kit.google_request` (apps never see a token).
`core/rivia_appkit.py` is an app's only Rivia import; apps may import only the Python standard library and the kit.
A tool may list `"needs_scopes"` in its manifest entry (a subset of the app's `google_scopes`); the loader checks them before showing a Confirm card or running the tool, and answers `needs_google_permission` if one is not granted.
