# Google Files connector

Creates, reads, and safely edits Google Docs, Sheets, and Slides that Rivia created herself using the existing `drive.file` permission (no new Google scope is requested).
All Google requests go through `rivia_appkit.google_request` and are checked by the core per-connector guard in `core/rivia_google.py`, which restricts hosts, methods, paths, query fields, and file IDs strictly to files recorded in this connector's own `files.db`.
Never touches backup files, the History Ledger, or other Drive files, and exposes no delete, share, or move tool.
