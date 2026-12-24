# Scripts in files connector

Adds, reads, and updates one small Google Apps Script inside a Google Doc, Sheet, or Slides file that Rivia created herself, after confirmation.
All requests to `script.googleapis.com` go through `rivia_appkit.google_request` and are checked by `core/rivia_google_scripts.py`, which enforces the single-file `*.currentonly` scope, locked `urlFetchWhitelist`, and JavaScript safety checks.
Never runs, deploys, publishes, schedules, or deletes scripts, and never touches files Rivia did not create.
