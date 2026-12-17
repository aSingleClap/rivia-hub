# connectors/: plug-and-play tool folders for Rivia

Each connector is a subfolder (`connectors/<name>/`) with `manifest.json`, one Python module (siblings cannot import each other yet), and its own `tests/`.
Tool functions must be plain sync functions without `*args` or `**kwargs`; every `acts` tool must declare a matching `summary_fn` for phone Confirm cards, and tools may return `"log": {"note", "details"}` for the day log.
A connector's data lives only in `~/rivia/connectors/<name>/`, created on first use through the kit (data folder fallback: `connectors/<name>/`, else the older `apps/<name>/`); Google calls go only through `kit.google_request` or `kit.maps_request` (connectors never see a token or key).
`core/rivia_appkit.py` is a connector's only Rivia import; connectors may import only the Python standard library and the kit.
A tool may list `"needs_scopes"` in its manifest entry (a subset of the connector's `google_scopes`); the loader checks them before showing a Confirm card or running the tool, and answers `needs_google_permission` if one is not granted. A manifest may also declare an optional `"depends"` list (up to 20 `{connector|tool|skill|routine}` items); when any dependency is unmet, the connector's tools, skills and routines stay unavailable without changing any switch, and cycles are refused at load time.
