# apps/: plug-and-play tool folders for Rivia

Each app is a subfolder (`apps/<name>/`) with `manifest.json`, one Python module (siblings cannot import each other yet), and its own `tests/`.
Tool functions must be plain sync functions without `*args` or `**kwargs`; at server start `core/rivia_apps.py` validates and loads each app under an off-by-default switch (`app.<name>`).
An app's data lives only in `~/rivia/apps/<name>/`, created on first use through the kit.
`core/rivia_appkit.py` is an app's only Rivia import; apps may import only the Python standard library and the kit.
