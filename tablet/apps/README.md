# apps/: plug-and-play tool folders for Rivia

Each app is a subfolder (`apps/<name>/`) with `manifest.json`, one Python module (siblings cannot import each other yet), and its own `tests/`.
Tool functions must be plain sync functions without `*args` or `**kwargs`; every `acts` tool must declare a matching `summary_fn` for phone Confirm cards, and tools may return `"log": {"note", "details"}` for the day log.
An app's data lives only in `~/rivia/apps/<name>/`, created on first use through the kit; Google calls go only through `kit.google_request` (apps never see a token).
`core/rivia_appkit.py` is an app's only Rivia import; apps may import only the Python standard library and the kit.
