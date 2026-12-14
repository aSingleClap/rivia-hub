# apps/: plug-and-play tool folders for Rivia

Each app is a subfolder (`apps/<name>/`) with `manifest.json`, one Python module (siblings cannot import each other yet), and its own `tests/`.
Tool functions must be plain sync functions without `*args` or `**kwargs`; every `acts` tool must declare a matching `summary_fn` for phone Confirm cards, and tools may return `"log": {"note", "details"}` for the day log.
An app's data lives only in `~/rivia/apps/<name>/`, created on first use through the kit; Google calls go only through `kit.google_request` or `kit.maps_request` (apps never see a token or key).
`core/rivia_appkit.py` is an app's only Rivia import; apps may import only the Python standard library and the kit.
A tool may list `"needs_scopes"` in its manifest entry (a subset of the app's `google_scopes`); the loader checks them before showing a Confirm card or running the tool, and answers `needs_google_permission` if one is not granted. A manifest may also declare an optional `"depends"` list (up to 20 `{plugin|tool|skill|routine}` items); when any dependency is unmet, the plugin's tools, skills and routines stay unavailable without changing any switch, and cycles are refused at load time.
