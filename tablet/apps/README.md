# apps/: plug-and-play tool folders for Rivia

Each app is a subfolder (`apps/<name>/`) holding a `manifest.json`, its tool module, and its own `tests/`.
At server start `core/rivia_apps.py` validates and loads each app under an off-by-default switch (`app.<name>`).
An app's data lives only in `~/rivia/apps/<name>/`, created on first use through the kit.
`core/rivia_appkit.py` is an app's only door into Rivia; apps may import only the Python standard library, their own files, and the kit.
